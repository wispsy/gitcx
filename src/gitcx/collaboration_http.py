"""Bearer-authenticated JSON collaboration and merge-policy management routes."""

from dataclasses import asdict

from expose_api import JSONResponse

from .browsing import BrowserNotFound
from .domain import Action
from .merge_policy import MergePolicyService, MergeRule
from .permissions import PermissionDenied
from .pull_requests import PullRequestService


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
