"""Git hosting domain and explicit permission contracts."""

from .backend import BackendMismatch, RepositoryBackend, RepositoryInfo, REQUIRED_CAPABILITIES
from .domain import AccessGrant, Action, Membership, OrganizationRole, Owner, OwnerKind, Permission, Principal, RepositoryRecord, Slug, StorageId, Visibility
from .permissions import PermissionDenied, allowed, require_permission, require_scope, scope_allows, visible_repositories
from .catalog import AuditEvent, Catalog, CatalogConflict, CatalogError, CredentialMetadata, EventKind, OutboxJob
from .provisioning import GitdxBackend, HostedRepository, ProvisioningError, RepositoryService
from .authentication import AuthenticationError, IssuedToken, TokenAuth
from .branch_policy import BranchPolicy, BranchRule
from .ref_policy import RefDecision, RefPolicyResult, RefPolicyService, RefReason
from .receive import HostedReceiveResult, ReceiveService
from .jobs import ActivityProjection, ClaimedJob, JobQueue, PermanentJobError, Worker, WorkerLimits
from .webhooks import DestinationPolicy, PinnedHTTPTransport, Webhook, WebhookService
from .browsing import BrowserLimits, BrowserNotFound, BrowserService, BrowserSnapshot
from .merge_policy import EffectiveMergePolicy, MergeMethod, MergePolicyService, MergeRule, MergeSettings
from .pull_requests import PullComment, PullComparison, PullRequest, PullRequestService, PullReview, PullState, ReviewDecision, ReviewSummary
from .merging import CheckedMerge, MergeService
from .snapshots import SnapshotError, SnapshotInfo, SnapshotLimits, backup_data_root, verify_snapshot
from .restoration import RestoreInfo, restore_snapshot
from .operations import OperationBudgetExceeded, Operations, OperationsError, QuotaExceeded, QuotaPolicy
from .retention import RetentionPlan, retention_plan

__all__ = ["AccessGrant", "Action", "Membership", "OrganizationRole", "Owner", "OwnerKind",
           "Permission", "Principal", "RepositoryRecord", "Slug", "StorageId", "Visibility",
           "RepositoryBackend", "RepositoryInfo", "PermissionDenied", "allowed",
           "require_permission", "visible_repositories"]
__all__ += ["AuditEvent", "Catalog", "CatalogConflict", "CatalogError", "CredentialMetadata", "EventKind", "OutboxJob"]
__all__ += ["GitdxBackend", "HostedRepository", "ProvisioningError", "RepositoryService"]
__all__ += ["AuthenticationError", "IssuedToken", "TokenAuth", "require_scope", "scope_allows"]
__all__ += ["BackendMismatch", "REQUIRED_CAPABILITIES"]
__all__ += ["BranchPolicy", "BranchRule", "RefDecision", "RefPolicyResult", "RefPolicyService", "RefReason"]
__all__ += ['HostedReceiveResult', 'ReceiveService']
__all__ += ["ActivityProjection", "ClaimedJob", "JobQueue", "PermanentJobError", "Worker", "WorkerLimits"]
__all__ += ["DestinationPolicy", "PinnedHTTPTransport", "Webhook", "WebhookService"]
__all__ += ["BrowserLimits", "BrowserNotFound", "BrowserService", "BrowserSnapshot"]
__all__ += ["EffectiveMergePolicy", "MergeMethod", "MergePolicyService", "MergeRule", "MergeSettings"]
__all__ += ["PullComment", "PullComparison", "PullRequest", "PullRequestService", "PullReview", "PullState", "ReviewDecision", "ReviewSummary"]
__all__ += ["CheckedMerge", "MergeService"]
__all__ += ["SnapshotError", "SnapshotInfo", "SnapshotLimits", "backup_data_root", "verify_snapshot"]
__all__ += ["RestoreInfo", "restore_snapshot"]
__all__ += ["OperationBudgetExceeded", "Operations", "OperationsError", "QuotaExceeded", "QuotaPolicy"]
__all__ += ["RetentionPlan", "retention_plan"]
__all__ += ["create_app"]


def create_app(*args, **kwargs):
    """Load the optional HTTP adapter only when explicitly selected."""
    from .management import create_app as factory
    return factory(*args, **kwargs)


def main() -> None:
    from .cli import main as run
    raise SystemExit(run())
