"""Real HTTP preview/publication, durable failures and bounded worker admission."""

import asyncio
import threading
import unittest
from unittest.mock import patch

from gitcx import BranchRule, Catalog, MergeMethod, MergeService, Principal
import test_collaboration_http as collaboration
from test_merge_plans import commit
from test_permissions import OWNER, READER, WRITER, OUTSIDER
from test_receive import descriptor_mechanism
import gitdx.ref_transaction as transactions


serve=collaboration.serve
create_app=getattr(collaboration,"create_app",None)


@unittest.skipIf(serve is None,"install the http extra for checked merge tests")
class MergeHTTPTests(unittest.IsolatedAsyncioTestCase):
    request=collaboration.CollaborationHTTPTests.request
    create=collaboration.CollaborationHTTPTests.create

    def setUp(self):
        collaboration.CollaborationHTTPTests.setUp(self)
        for record in self.records:
            repo=self.backend.open_repository(record.storage_id)
            base=commit(repo,b"one\ntwo\nthree\nfour\nfive\n")
            head=commit(repo,b"one\ntwo\nthree\nfour\nTHEIRS\n",(base,))
            for ref,oid in (("refs/heads/main",base),("refs/heads/feature",head)):
                repo.refs.update(ref,oid,expected=repo.refs.read(ref).oid)

    async def preview(self,server,pull,record=None,**changes):
        path="/api/repositories/"+(record or self.record).id+"/pulls/"+pull["id"]
        status,_,value=await self.request(server,"POST",path+"/merge-preview",value={"expected_revision":pull["revision"]},**changes)
        self.assertEqual(status,200,value)
        return path,value

    async def test_previews_all_methods_both_formats_and_escaped_parent_views(self):
        async with serve(self.app,port=0) as server:
            for record in self.records:
                for method in MergeMethod:
                    pull=await self.create(server,record=record,method=method.value)
                    path,preview=await self.preview(server,pull,record,user=READER)
                    self.assertEqual(preview["method"],method.value)
                    self.assertEqual(len(preview["parents"]),2 if method is MergeMethod.NO_FF else 1)
                    self.assertEqual(len(preview["proposal"]),64)
                    self.assertEqual((await self.preview(server,pull,record))[1],preview)
                    status,headers,body=await self.request(server,"GET","/repos/"+record.id+"/pulls/"+pull["id"])
                    self.assertEqual(status,200,body)
                    self.assertIn(preview["tree"].encode(),body)
                    self.assertIn(b"&lt;script&gt;Feature",body)
                    self.assertNotIn(b"<script>",body)
                    self.assertEqual(headers["cache-control"],"no-store")
                    self.assertEqual((await self.request(server,"POST",path+"/merge",user=READER,value={"expected_revision":1,"proposal":preview["proposal"]}))[0],404)

    async def test_two_user_checked_publication_all_methods_and_receipt_routes(self):
        repo=self.backend.open_repository(self.record.storage_id)
        base=repo.refs.read("refs/heads/main").oid;head=repo.refs.read("refs/heads/feature").oid
        with descriptor_mechanism():
            async with serve(self.app,port=0) as server:
                for method in MergeMethod:
                    ref="refs/heads/target-"+method.value
                    target=commit(repo,b"OURS\ntwo\nthree\nfour\nfive\n",(base,)) if method in (MergeMethod.GIT_DEFAULT,MergeMethod.SQUASH) else base
                    repo.refs.update(ref,target,expected=None)
                    with Catalog(self.root/"catalog.sqlite3") as catalog:
                        version=catalog.branch_policy(Principal(OWNER),self.record.id).version
                        catalog.set_branch_rule(Principal(OWNER),BranchRule(self.record.id,ref,require_review=True),expected_version=version,now=5)
                    pull=await self.create(server,method=method.value,base_ref=ref)
                    path,preview=await self.preview(server,pull)
                    body={"expected_revision":1,"proposal":preview["proposal"]}
                    self.assertEqual((await self.request(server,"POST",path+"/merge",value=body))[0],409)
                    self.assertEqual((await self.request(server,"POST",path+"/merge",user=OUTSIDER,value=body))[0],404)
                    self.assertEqual((await self.request(server,"POST",path+"/reviews",user=WRITER,value={"expected_revision":1,"decision":"approve"}))[0],201)
                    status,_,outcome=await self.request(server,"POST",path+"/merge",value=body)
                    self.assertEqual(status,200,outcome)
                    self.assertEqual(outcome["status"],"completed")
                    self.assertEqual(outcome["target"],preview["target"])
                    self.assertEqual(repo.refs.read("refs/heads/feature").oid,head)
                    self.assertEqual((await self.request(server,"GET",path))[2]["state"],"merged")
                    self.assertEqual((await self.request(server,"POST",path+"/merge",value=body))[0],409)
                    history=(await self.request(server,"GET",path+"/merges"))[2]["items"]
                    self.assertEqual(history,[outcome])
                    operation=self.path+"/merges/"+outcome["operation_id"]
                    self.assertEqual((await self.request(server,"GET",operation))[2],outcome)
                    self.assertEqual((await self.request(server,"GET",operation,user=OUTSIDER))[0],404)
                    other="/api/repositories/"+self.records[0].id+"/merges/"+outcome["operation_id"]
                    self.assertEqual((await self.request(server,"GET",other))[0],404)
                    page=(await self.request(server,"GET","/repos/"+self.record.id+"/pulls/"+pull["id"]))[2]
                    self.assertIn(preview["target"].encode(),page)

    async def test_stale_fingerprints_expiry_and_invalid_bodies_cannot_publish(self):
        async with serve(self.app,port=0) as server:
            pull=await self.create(server);path,preview=await self.preview(server,pull)
            body={"expected_revision":1,"proposal":"0"*64}
            self.assertEqual((await self.request(server,"POST",path+"/merge",value=body))[0],409)
            for proposal in (True,"short","f"*65):
                self.assertEqual((await self.request(server,"POST",path+"/merge",value={**body,"proposal":proposal}))[0],400)
            self.assertEqual((await self.request(server,"GET",path+"/merges?limit=101"))[0],400)
            original=self.app.state["management_body_limit"]
            self.app.state["management_body_limit"]=8
            self.assertEqual((await self.request(server,"POST",path+"/merge-preview",value={"expected_revision":1}))[0],413)
            self.app.state["management_body_limit"]=original
            from expose_api import HTTPRequest
            read=HTTPRequest.body
            async def expire(request,*args,**options):
                value=await read(request,*args,**options);self.now=100;return value
            with patch.object(HTTPRequest,"body",expire):
                self.assertEqual((await self.request(server,"POST",path+"/merge",value={"expected_revision":1,"proposal":preview["proposal"]}))[0],401)

    async def test_http_database_failure_retains_a_durable_prepared_receipt(self):
        with descriptor_mechanism():
            async with serve(self.app,port=0) as server:
                pull=await self.create(server);path,preview=await self.preview(server,pull)
                with patch.object(Catalog,"_finish_receive",side_effect=OSError("catalog unavailable")):
                    status,_,_=await self.request(server,"POST",path+"/merge",value={"expected_revision":1,"proposal":preview["proposal"]})
                self.assertEqual(status,503)
                history=(await self.request(server,"GET",path+"/merges"))[2]["items"]
                self.assertEqual(len(history),1)
                self.assertEqual(history[0]["status"],"prepared")
                self.assertIsNone(history[0]["result"])
                repo=self.backend.open_repository(self.record.storage_id)
                self.assertEqual(repo.refs.read("refs/heads/main").oid.hex,preview["target"])
                self.assertEqual((await self.request(server,"GET",path))[2]["state"],"open")

    async def test_http_tied_recovery_requires_admin_and_allows_safe_retry(self):
        with descriptor_mechanism():
            async with serve(self.app,port=0) as server:
                pull=await self.create(server);path,preview=await self.preview(server,pull)
                original=transactions._put
                def fail(store,name,data):
                    original(store,name,data)
                    if name=="refs/heads/main":raise OSError("interrupted")
                body={"expected_revision":1,"proposal":preview["proposal"]}
                with patch.object(transactions,"_put",fail):
                    status,_,operation=await self.request(server,"POST",path+"/merge",value=body)
                self.assertEqual(status,409,operation);self.assertEqual(operation["status"],"unknown")
                recover=self.path+"/merges/"+operation["operation_id"]+"/recover"
                self.assertEqual((await self.request(server,"POST",recover,user=WRITER,value={}))[0],404)
                status,_,resolved=await self.request(server,"POST",recover,value={})
                self.assertEqual(status,200,resolved);self.assertEqual(resolved["status"],"rejected")
                self.assertEqual((await self.request(server,"POST",path+"/merge",value=body))[0],200)

    async def test_merge_admission_does_not_block_other_requests(self):
        self.app=create_app(self.root,clock=lambda:self.now,max_merges=1)
        entered=threading.Event();release=threading.Event();original=MergeService.prepare
        def delayed(service,*args,**options):
            entered.set()
            if not release.wait(3):raise RuntimeError("test worker was not released")
            return original(service,*args,**options)
        async with serve(self.app,port=0) as server:
            pull=await self.create(server);path=self.path+"/pulls/"+pull["id"]+"/merge-preview"
            with patch.object(MergeService,"prepare",delayed):
                first=asyncio.create_task(self.request(server,"POST",path,value={"expected_revision":1}))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait,2))
                    self.assertEqual((await self.request(server,"GET","/healthz"))[0],200)
                    self.assertEqual((await self.request(server,"POST",path,value={"expected_revision":1}))[0],503)
                finally:release.set()
                self.assertEqual((await first)[0],200)
