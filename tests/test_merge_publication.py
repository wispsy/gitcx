"""Checked publication, live policy races and truthful cross-store recovery."""

from contextlib import closing
from dataclasses import replace
import sqlite3
import threading
import unittest
from unittest.mock import patch

from gitdx import ObjectQuarantine, PushCommand, RefLocked, RefRecoveryRequired, Repository, UnsupportedFormat
from gitdx.confined_fs import supported
import gitdx.ref_transaction as transactions
from gitcx import (Action, BranchRule, Catalog, CatalogConflict, EventKind, MergeMethod,
                   MergePolicyService, MergeService, PermissionDenied, Principal, PullState,
                   RefPolicyService, RefReason, TokenAuth)
from test_merge_plans import MergeFixture, commit
from test_permissions import OWNER, WRITER, READER, OUTSIDER
from test_receive import descriptor_mechanism


class MergePublicationTests(MergeFixture, unittest.TestCase):
    def approve(self,pull):
        self.pulls.review(self.writer,pull.id,decision="approve",expected_revision=pull.revision)

    def checked(self,method=MergeMethod.GIT_DEFAULT,record=None):
        pull=self.pull(method,record)
        return self.merges.prepare(self.owner,pull.id,expected_revision=pull.revision)

    def test_all_methods_publish_reviewed_results_preserve_source_and_restart(self):
        with descriptor_mechanism(), patch("subprocess.Popen",side_effect=AssertionError("runtime helper")):
            for i,(divergent,method) in enumerate((d,m) for d in (False,True) for m in MergeMethod if not(d and m is MergeMethod.FF_ONLY)):
                record,repo,base,head=self.fixture(divergent=divergent,id=f"{i+7:x}"*32)
                self.catalog.set_branch_rule(self.owner,BranchRule(record.id,"refs/heads/main",require_review=True),expected_version=0,now=4)
                checked=self.checked(method,record);self.approve(checked.pull)
                source=(repo.git_dir/"refs/heads/feature").read_bytes()
                outcome=self.merges.publish(self.owner,checked)
                self.assertEqual(outcome["status"],"completed")
                self.assertFalse(outcome["result"]["atomic"])
                self.assertEqual(repo.refs.read("refs/heads/main").oid,checked.prepared.target)
                self.assertEqual((repo.git_dir/"refs/heads/feature").read_bytes(),source)
                self.assertEqual(repo.refs.read("refs/heads/feature").oid,head)
                self.assertEqual(self.pulls.get(self.owner,checked.pull.id).state,PullState.MERGED)
                self.assertEqual(outcome["parents"],[p.hex for p in checked.commit.parents])
                with Catalog(self.catalog.path) as restarted:
                    service=MergeService(restarted,self.backend,clock=lambda:10)
                    self.assertEqual(service.operation(self.owner,outcome["operation_id"]),outcome)
                with self.assertRaises(CatalogConflict):self.pulls.set_open(self.owner,checked.pull.id,open=True,expected_revision=2)
                self.assertTrue(any(e.kind is EventKind.PULL_MERGED for e in self.catalog.repository_events(self.owner,record.id)))

    def test_reviews_method_forgery_permissions_and_noop_refuse_before_writing(self):
        self.catalog.set_branch_rule(self.owner,BranchRule(self.record.id,"refs/heads/main",require_review=True),expected_version=0,now=4)
        checked=self.checked()
        with descriptor_mechanism():
            with self.assertRaises(CatalogConflict):self.merges.publish(self.owner,checked)
            self.approve(checked.pull)
            original=RefPolicyService(self.catalog,self.backend).evaluate(self.owner,self.record.id,
                (PushCommand(b"refs/heads/main",self.base,self.head),),now=10)
            self.assertEqual(original.decisions[0].reason,RefReason.REVIEW_REQUIRED)
            forged=replace(checked,prepared=replace(checked.prepared,target=self.base))
            with self.assertRaises(CatalogConflict):self.merges.publish(self.owner,forged)
            with self.assertRaises(PermissionDenied):self.merges.publish(Principal(READER),checked)
            self.pulls.review(self.writer,checked.pull.id,decision="request-changes",expected_revision=1)
            with self.assertRaises(CatalogConflict):self.merges.publish(self.owner,checked)
        self.assertEqual(self.repo.refs.read("refs/heads/main").oid,self.base)
        self.assertIsNone(self.catalog._connection.execute("SELECT 1 FROM pull_merges").fetchone())
        self.repo.refs.update("refs/heads/main",self.head,expected=self.base)
        noop=self.checked()
        with self.assertRaises(CatalogConflict):self.merges.publish(self.owner,noop)

    def test_public_profile_refuses_sha1_and_unqualified_platforms_before_receipts(self):
        record,_,_,_=self.fixture("sha1",id="e"*32)
        for checked in (self.checked(record=record),self.checked()):
            if checked.pull.repository_id==self.record.id and supported():continue
            with self.assertRaises(UnsupportedFormat):self.merges.publish(self.owner,checked)
        self.assertIsNone(self.catalog._connection.execute("SELECT 1 FROM pull_merges").fetchone())

    def test_base_head_policy_method_review_grant_and_expiry_races_refuse(self):
        for i,mode in enumerate(("base","head","policy","method","review","grant","expiry")):
            with self.subTest(mode=mode),descriptor_mechanism():
                record,repo,base,head=self.fixture(id=f"{i+7:x}"*32)
                checked=self.checked(record=record);self.approve(checked.pull)
                self.now=10
                issued=TokenAuth(self.catalog).issue(self.owner,scopes={Action.ADMIN},expires_at=100,now=2)
                actor=TokenAuth(self.catalog).authenticate(issued.reveal(),now=10) if mode=="expiry" else self.writer if mode=="grant" else self.owner
                original=ObjectQuarantine.promote
                def change(incoming):
                    result=original(incoming)
                    with Catalog(self.catalog.path) as catalog:
                        if mode in ("base","head"):
                            ref="refs/heads/"+("main" if mode=="base" else "feature")
                            old=base if mode=="base" else head
                            newer=commit(repo,b"advanced\n",(old,));repo.refs.update(ref,newer,expected=old)
                        elif mode=="policy":catalog.set_branch_rule(self.owner,BranchRule(record.id,"refs/heads/main",require_review=True),expected_version=0,now=11)
                        elif mode=="method":MergePolicyService(catalog).configure(self.owner,record.id,allowed={MergeMethod.SQUASH},default=MergeMethod.SQUASH,expected_version=0)
                        elif mode=="review":
                            from gitcx import PullRequestService
                            PullRequestService(catalog,self.backend,clock=lambda:11).review(self.writer,checked.pull.id,decision="request-changes",expected_revision=1)
                        elif mode=="grant":catalog.revoke_grant(self.owner,record.id,WRITER,now=11)
                        else:self.now=100
                    return result
                with patch.object(ObjectQuarantine,"promote",change):
                    try:outcome=self.merges.publish(actor,checked)
                    except PermissionDenied:
                        self.now=10
                        operation=self.catalog._connection.execute("SELECT operation_id FROM pull_merges WHERE repository_id=?",(record.id,)).fetchone()[0]
                        outcome=self.merges.operation(self.owner,operation)
                self.now=10
                self.assertEqual(outcome["status"],"rejected")
                self.assertEqual(self.pulls.get(self.owner,checked.pull.id).state,PullState.OPEN)
                self.assertNotEqual(repo.refs.read("refs/heads/main").oid,checked.prepared.target)

    def test_catalog_and_source_locks_cover_final_review_and_ref_checks(self):
        checked=self.checked();original=RefPolicyService._decide;observed=[]
        def decide(service,*args,**options):
            if (self.repo.git_dir/"packed-refs.lock").exists():
                self.assertTrue(service.catalog._connection.in_transaction)
                with closing(sqlite3.connect(self.catalog.path,timeout=0)) as other:
                    with self.assertRaises(sqlite3.OperationalError):other.execute("BEGIN IMMEDIATE")
                with self.assertRaises((RefLocked,RefRecoveryRequired)):self.repo.refs.update("refs/heads/feature",self.base,expected=self.head)
                observed.append(True)
            return original(service,*args,**options)
        with descriptor_mechanism(),patch.object(RefPolicyService,"_decide",decide):
            self.assertEqual(self.merges.publish(self.owner,checked)["status"],"completed")
        self.assertTrue(observed)

    def test_prepared_rollback_and_committed_cleanup_have_tied_recovery(self):
        with descriptor_mechanism():
            checked=self.checked();original=transactions._put
            def fail(store,name,data):
                original(store,name,data)
                if name=="refs/heads/main":raise OSError("interrupted after ref write")
            with patch.object(transactions,"_put",fail):outcome=self.merges.publish(self.owner,checked)
            self.assertEqual(outcome["status"],"unknown")
            with self.assertRaises(CatalogConflict):self.pulls.refresh(self.owner,checked.pull.id,expected_revision=1)
            with self.assertRaises(CatalogConflict):self.pulls.set_open(self.owner,checked.pull.id,open=False,expected_revision=1)
            with self.assertRaises(PermissionDenied):self.merges.recover(self.writer,outcome["operation_id"])
            recovered=self.merges.recover(self.owner,outcome["operation_id"])
            self.assertEqual(recovered["status"],"rejected")
            self.assertEqual(self.repo.refs.read("refs/heads/main").oid,self.base)
            with patch.object(transactions,"_retire",side_effect=OSError("interrupted retirement")):
                accepted=self.merges.publish(self.owner,checked)
            self.assertEqual(accepted["status"],"completed")
            self.assertTrue(accepted["result"]["ref_transaction"]["journal_pending"])
            recovered=self.merges.recover(self.owner,accepted["operation_id"])
            self.assertFalse(recovered["result"]["ref_transaction"]["journal_pending"])
            events=self.catalog.repository_events(self.owner,self.record.id)
            self.assertEqual(sum(e.kind is EventKind.PULL_MERGED for e in events),1)

    def test_database_finalize_failure_preserves_observed_receipt_for_recovery(self):
        checked=self.checked();original=Catalog._event
        def fail(catalog,kind,*args,**options):
            original(catalog,kind,*args,**options)
            if kind is EventKind.PULL_MERGED:raise OSError("catalog unavailable")
        with descriptor_mechanism():
            with patch.object(Catalog,"_event",fail):outcome=self.merges.publish(self.owner,checked)
            self.assertEqual(outcome["status"],"unknown")
            self.assertEqual(self.pulls.get(self.owner,checked.pull.id).state,PullState.OPEN)
            # A later native write is not the evidence used for completion.
            later=commit(self.repo,b"later\n",(checked.prepared.target,))
            self.repo.refs.update("refs/heads/main",later,expected=checked.prepared.target)
            recovered=self.merges.recover(self.owner,outcome["operation_id"])
            self.assertEqual(recovered["status"],"completed")
            self.assertEqual(self.repo.refs.read("refs/heads/main").oid,later)

    def test_untied_database_failure_never_infers_success_from_matching_tips(self):
        checked=self.checked()
        with descriptor_mechanism():
            with patch.object(Catalog,"_finish_receive",side_effect=OSError("catalog unavailable")),self.assertRaises(OSError):
                self.merges.publish(self.owner,checked)
            operation=self.catalog._connection.execute("SELECT operation_id FROM pull_merges").fetchone()[0]
            outcome=self.merges.operation(self.owner,operation)
            self.assertEqual(outcome["status"],"prepared");self.assertIsNone(outcome["result"])
            self.assertEqual(self.repo.refs.read("refs/heads/main").oid,checked.prepared.target)
            with self.assertRaises(CatalogConflict):self.merges.recover(self.owner,operation)
            self.assertEqual(self.pulls.get(self.owner,checked.pull.id).state,PullState.OPEN)
            with self.assertRaises(PermissionDenied):self.merges.operation(Principal(OUTSIDER),operation)

    def test_cancellation_clears_attempt_without_marking_the_request_merged(self):
        checked=self.checked();cancel=threading.Event();cancel.set()
        with descriptor_mechanism():outcome=self.merges.publish(self.owner,checked,cancel=cancel)
        self.assertEqual(outcome["status"],"rejected")
        self.assertFalse(outcome["active"])
        self.assertEqual(self.repo.refs.read("refs/heads/main").oid,self.base)

    def test_race_before_engine_intake_is_a_known_refusal(self):
        for i,ref in enumerate(("refs/heads/main","refs/heads/feature")):
            record,repo,base,head=self.fixture(id=f"{i+7:x}"*32)
            checked=self.checked(record=record);original=Repository.publish_bare_merge
            def moved(engine,*args,**options):
                old=base if ref.endswith("main") else head
                new=commit(engine,b"racing\n",(old,));engine.refs.update(ref,new,expected=old)
                return original(engine,*args,**options)
            with descriptor_mechanism(),patch.object(Repository,"publish_bare_merge",moved):
                result=self.merges.publish(self.owner,checked)
            self.assertEqual(result["status"],"rejected")
            self.assertFalse(result["active"])

    def test_published_and_collaboration_catalogs_upgrade_without_losing_state(self):
        from gitcx import GitdxBackend, PullRequestService, RepositoryService, Slug
        from test_permissions import repository
        for version in (6,9):
            path=self.root/("legacy-"+str(version)+".sqlite3")
            backend=GitdxBackend(self.root/("legacy-"+str(version)+"-git"))
            with patch("gitcx.catalog.SCHEMA_VERSION",version),Catalog(path) as old:
                old.create_account(OWNER,Slug("owner"),now=1)
                record=repository(object_format="sha256")
                RepositoryService(old,backend).create(self.owner,record,now=2)
                repo=backend.open_repository(record.storage_id)
                base=commit(repo,b"base\n");head=commit(repo,b"head\n",(base,))
                repo.refs.update("refs/heads/main",base,expected=None)
                repo.refs.update("refs/heads/feature",head,expected=None)
                issued=TokenAuth(old).issue(self.owner,scopes={Action.ADMIN},expires_at=100,now=3)
                pull=PullRequestService(old,backend,clock=lambda:10).create(self.owner,record.id,title="Legacy",base_ref="refs/heads/main",head_ref="refs/heads/feature") if version==9 else None
                events=old.repository_events(self.owner,record.id)
            with Catalog(path) as upgraded:
                actor=TokenAuth(upgraded).authenticate(issued.reveal(),now=10)
                self.assertEqual(upgraded.repository_events(actor,record.id),events)
                self.assertEqual(upgraded.get_repository(actor,record.id),record)
                self.assertEqual(upgraded._connection.execute("PRAGMA user_version").fetchone()[0],10)
                if pull:self.assertEqual(PullRequestService(upgraded,backend,clock=lambda:10).get(actor,pull.id),pull)
