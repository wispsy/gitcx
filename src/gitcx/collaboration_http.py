"""Bearer-authenticated JSON collaboration and merge-policy management routes."""

import asyncio
from dataclasses import asdict
import re
import threading

from expose_api import JSONResponse
from gitdx import MergeRefused, ObjectLimitExceeded, TransferCancelled, UnsafePath, UnsupportedFormat

from .browsing import BrowserNotFound
from .catalog import Catalog, CatalogConflict
from .domain import Action
from .merge_policy import MergePolicyService, MergeRule
from .permissions import PermissionDenied
from .pull_requests import PullRequestService
from .merging import MergeService


def _pull(record):
    value = asdict(record)
    value.update(base=record.base.hex, head=record.head.hex)
    return value


def _settings(settings):
    return {"repository_id": settings.repository_id, "version": settings.version,
            "default": settings.default.value, "allowed": sorted(settings.allowed)}


def install_collaboration_routes(app, *, authorized, json_body, identifier, pagination, protected, clock, limits=None):
    def response(value, status=200):
        return JSONResponse(value, status=status, headers={"Cache-Control": "no-store", "Vary": "Authorization"})

    def service(catalog):
        return PullRequestService(catalog, app.state["backend"], limits=limits, clock=clock)

    def target(request, catalog, actor, action=Action.READ):
        repository_id = identifier(request)
        catalog.get_repository(actor, repository_id, action=action)
        pull = service(catalog).get(actor, identifier(request, "pull_request_id"))
        if pull.repository_id != repository_id:
            raise PermissionDenied("pull request not found or permission denied")
        return pull

    @app.exception_handler(BrowserNotFound)
    def missing(request, exception):
        return response({"error": {"code": "not_found", "message": "resource not found or permission denied"}}, 404)

    root = "/api/repositories/{repository_id}"
    pulls = root + "/pulls"
    detail = pulls + "/{pull_request_id}"

    def merges(catalog):
        return MergeService(catalog,app.state["backend"],clock=clock,receive_limits=app.state["merge_receive_limits"])

    async def merge_work(request, operation):
        slots=app.state["merge_slots"]
        if not slots.acquire(blocking=False):
            return response({"error":{"code":"capacity","message":"merge capacity reached"}},503)
        cancel=threading.Event()
        def work():
            # Authentication is short-lived. The service owns the durable
            # prepare/publication/completion boundaries on its own connection.
            with authorized(request) as (selected,actor):database=selected.path
            with Catalog(database) as catalog:
                return operation(catalog,actor,cancel)
        worker=asyncio.create_task(asyncio.to_thread(work))
        try:
            await asyncio.wait((worker,))
            return worker.result()
        except asyncio.CancelledError:
            cancel.set()
            while not worker.done():
                try:await asyncio.wait((worker,))
                except asyncio.CancelledError:continue
            if not worker.cancelled():worker.exception()
            raise
        except (MergeRefused,UnsafePath):
            return response({"error":{"code":"merge_refused","message":"selected method cannot integrate this comparison"}},409)
        except ObjectLimitExceeded:
            return response({"error":{"code":"merge_limit","message":"merge exceeds the selected resource limits"}},413)
        except UnsupportedFormat:
            return response({"error":{"code":"merge_profile","message":"operation requires a supported merge profile; hosted writes require SHA-256 on qualified Linux storage"}},409)
        finally:slots.release()

    def preview(checked):
        return {"pull_id":checked.pull.id,"revision":checked.pull.revision,"method":checked.pull.method.value,
            "base":checked.pull.base.hex,"head":checked.pull.head.hex,"state":checked.prepared.plan.state,
            "target":checked.prepared.target.hex,"tree":checked.commit.tree.hex,
            "parents":[p.hex for p in checked.commit.parents],"proposal":checked.fingerprint}

    @app.route(detail + "/merge-preview", methods=("POST",), **protected)
    async def merge_preview(request):
        with authorized(request) as (catalog,actor):target(request,catalog,actor)
        body=await json_body(request,("expected_revision",))
        def work(catalog,actor,cancel):
            pull=target(request,catalog,actor)
            if cancel.is_set():raise TransferCancelled("request cancelled")
            return response(preview(merges(catalog).prepare(actor,pull.id,**body)))
        return await merge_work(request,work)

    @app.route(detail + "/merge", methods=("POST",), **protected)
    async def merge_pull(request):
        with authorized(request) as (catalog,actor):target(request,catalog,actor,Action.WRITE)
        body=await json_body(request,("expected_revision","proposal"))
        if not isinstance(body["proposal"],str) or not re.fullmatch(r"[0-9a-f]{64}",body["proposal"]):raise ValueError("invalid merge proposal")
        def work(catalog,actor,cancel):
            pull=target(request,catalog,actor,Action.WRITE);service=merges(catalog)
            if cancel.is_set():raise TransferCancelled("request cancelled")
            checked=service.prepare(actor,pull.id,expected_revision=body["expected_revision"])
            if checked.fingerprint!=body["proposal"]:
                raise CatalogConflict("merge preview changed")
            outcome=service.publish(actor,checked,cancel=cancel)
            return response(outcome,200 if outcome["status"]=="completed" else 409)
        return await merge_work(request,work)

    @app.route(detail + "/merges", **protected)
    def merge_history(request):
        query=request.query_params
        if set(query)-{"limit","after"} or any(len(query.getlist(k))!=1 for k in query):raise ValueError("invalid merge history query")
        value=query.get("limit","50")
        if not re.fullmatch(r"[0-9]{1,3}",value):raise ValueError("invalid page size")
        with authorized(request) as (catalog,actor):
            pull=target(request,catalog,actor)
            records=merges(catalog).operations(actor,pull.id,limit=int(value),after=query.get("after",""))
            return response({"items":records,"next_after":records[-1]["operation_id"] if records else None})

    def merge_operation(request,catalog,actor,action=Action.READ):
        repository_id=identifier(request)
        catalog.get_repository(actor,repository_id,action=action)
        operation=merges(catalog).operation(actor,identifier(request,"operation_id"))
        if operation["repository_id"]!=repository_id:raise PermissionDenied("merge operation unavailable")
        return operation

    @app.route(root + "/merges/{operation_id}", **protected)
    def get_merge_operation(request):
        with authorized(request) as (catalog,actor):return response(merge_operation(request,catalog,actor))

    @app.route(root + "/merges/{operation_id}/recover", methods=("POST",), **protected)
    async def recover_merge(request):
        with authorized(request) as (catalog,actor):merge_operation(request,catalog,actor,Action.ADMIN)
        await json_body(request,())
        def work(catalog,actor,cancel):
            operation=merge_operation(request,catalog,actor,Action.ADMIN)
            return response(merges(catalog).recover(actor,operation["operation_id"],cancel=cancel))
        return await merge_work(request,work)

    @app.route(pulls, **protected)
    def list_pulls(request):
        with authorized(request) as (catalog, actor):
            records = service(catalog).list(actor, identifier(request), **pagination(request))
            return response({"items": [_pull(p) for p in records], "next_after": records[-1].number if records else None})

    @app.route(pulls, methods=("POST",), **protected)
    async def create_pull(request):
        with authorized(request) as (catalog, actor):
            catalog.get_repository(actor, identifier(request), action=Action.WRITE)
        body = await json_body(request, ("title", "base_ref", "head_ref"), ("body", "method"))
        with authorized(request) as (catalog, actor):
            pull = service(catalog).create(actor, identifier(request), **body)
            return response(_pull(pull), 201)

    @app.route(detail, **protected)
    def get_pull(request):
        with authorized(request) as (catalog, actor):return response(_pull(target(request, catalog, actor)))

    @app.route(detail + "/refresh", methods=("POST",), **protected)
    async def refresh_pull(request):
        with authorized(request) as (catalog, actor):target(request, catalog, actor, Action.WRITE)
        body = await json_body(request, ("expected_revision",), ("method",))
        with authorized(request) as (catalog, actor):
            pull = target(request, catalog, actor, Action.WRITE)
            return response(_pull(service(catalog).refresh(actor, pull.id, **body)))

    @app.route(detail + "/state", methods=("POST",), **protected)
    async def set_pull_state(request):
        with authorized(request) as (catalog, actor):target(request, catalog, actor, Action.WRITE)
        body = await json_body(request, ("expected_revision", "open"))
        with authorized(request) as (catalog, actor):
            pull = target(request, catalog, actor, Action.WRITE)
            return response(_pull(service(catalog).set_open(actor, pull.id, **body)))

    @app.route(detail + "/comments", **protected)
    def pull_comments(request):
        with authorized(request) as (catalog, actor):
            pull = target(request, catalog, actor)
            records = service(catalog).comments(actor, pull.id, **pagination(request))
            return response({"items": [asdict(p) for p in records], "next_after": records[-1].sequence if records else None})

    @app.route(detail + "/comments", methods=("POST",), **protected)
    async def comment_on_pull(request):
        with authorized(request) as (catalog, actor):target(request, catalog, actor, Action.WRITE)
        body = await json_body(request, ("expected_revision", "body"))
        with authorized(request) as (catalog, actor):
            pull = target(request, catalog, actor, Action.WRITE)
            return response(asdict(service(catalog).comment(actor, pull.id, **body)), 201)

    @app.route(detail + "/reviews", **protected)
    def pull_reviews(request):
        with authorized(request) as (catalog, actor):
            pull = target(request, catalog, actor)
            records = service(catalog).reviews(actor, pull.id, **pagination(request))
            summary = service(catalog).review_summary(actor, pull.id)
            return response({"items": [asdict(p) for p in records], "next_after": records[-1].sequence if records else None,
                "approvals": sorted(summary.approvals), "changes_requested": sorted(summary.changes_requested)})

    @app.route(detail + "/reviews", methods=("POST",), **protected)
    async def review_pull(request):
        with authorized(request) as (catalog, actor):target(request, catalog, actor, Action.WRITE)
        body = await json_body(request, ("expected_revision", "decision"), ("body",))
        with authorized(request) as (catalog, actor):
            pull = target(request, catalog, actor, Action.WRITE)
            return response(asdict(service(catalog).review(actor, pull.id, **body)), 201)

    @app.route(root + "/merge-policy", **protected)
    def merge_policy(request):
        with authorized(request) as (catalog, actor):
            repository_id = identifier(request)
            policy = MergePolicyService(catalog, clock=clock)
            return response({"settings": _settings(policy.settings(actor, repository_id)),
                "rules": [{"pattern": r.pattern, "allowed": sorted(r.allowed), "linear_history": r.linear_history}
                          for r in policy.rules(actor, repository_id)]})

    @app.route(root + "/merge-policy", methods=("PUT",), **protected)
    async def configure_merge_policy(request):
        with authorized(request) as (catalog, actor):
            catalog.get_repository(actor, identifier(request), action=Action.ADMIN)
        body = await json_body(request, ("expected_version", "allowed", "default"))
        if type(body["allowed"]) is not list:raise ValueError("allowed methods must be an array")
        with authorized(request) as (catalog, actor):
            selected = MergePolicyService(catalog, clock=clock).configure(actor, identifier(request), **body)
            return response(_settings(selected))

    @app.route(root + "/merge-policy/rules", methods=("PUT",), **protected)
    async def configure_merge_rule(request):
        with authorized(request) as (catalog, actor):
            catalog.get_repository(actor, identifier(request), action=Action.ADMIN)
        body = await json_body(request, ("expected_version", "pattern", "allowed"), ("linear_history",))
        if type(body["allowed"]) is not list:raise ValueError("allowed methods must be an array")
        with authorized(request) as (catalog, actor):
            rule = MergeRule(identifier(request), body["pattern"], body["allowed"], body.get("linear_history", False))
            selected = MergePolicyService(catalog, clock=clock).set_rule(actor, rule, expected_version=body["expected_version"])
            return response(_settings(selected))

    @app.route(root + "/merge-policy/rules", methods=("DELETE",), **protected)
    async def delete_merge_rule(request):
        with authorized(request) as (catalog, actor):
            catalog.get_repository(actor, identifier(request), action=Action.ADMIN)
        body = await json_body(request, ("expected_version", "pattern"))
        with authorized(request) as (catalog, actor):
            selected = MergePolicyService(catalog, clock=clock).delete_rule(actor, identifier(request), **body)
            return response(_settings(selected))
