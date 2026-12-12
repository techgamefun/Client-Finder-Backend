from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.orm import with_loader_criteria
from sqlalchemy import event

from app.models.auth import OrganizationMembership, User
from app.models.discovery import DiscoveryProviderJob, SearchKeyword
from app.models.email import (
    ConnectedGmailAccount,
    EmailTemplate,
    UserGmailAssignment,
)
from app.models.settings import ApplicationSettings, PageSpeedScanJob
from app.models.website import (
    Contact,
    CrawlerDomainFailure,
    ExcludedDomain,
    Website,
    WebsiteAhrefsDomainRatingJob,
    WebsiteAhrefsUsage,
    WebsiteClassificationJob,
    WebsiteCorpusAnalysisJob,
    WebsiteCrawlBatchImport,
    WebsiteCrawlJob,
    WebsiteGroup,
    WebsiteHypeStatFetchJob,
)
from app.models.email import PushSubscription, UserPreferences, UserPushPreferences
from app.models._base import TenantOwnedMixin
from app.tenant_context import get_tenant_context


_TENANT_MODELS = (
    Contact,
    SearchKeyword,
    DiscoveryProviderJob,
    WebsiteCorpusAnalysisJob,
    Website,
    WebsiteGroup,
    WebsiteHypeStatFetchJob,
    WebsiteAhrefsUsage,
    WebsiteAhrefsDomainRatingJob,
    WebsiteCrawlJob,
    WebsiteCrawlBatchImport,
    WebsiteClassificationJob,
    ExcludedDomain,
    CrawlerDomainFailure,
    ApplicationSettings,
    PageSpeedScanJob,
    PushSubscription,
    UserPushPreferences,
    UserPreferences,
)

_ORG_ID_MODELS = (
    ConnectedGmailAccount,
    UserGmailAssignment,
    EmailTemplate,
)


@event.listens_for(Session, "do_orm_execute")
def _scope_tenant_queries(execute_state: Any) -> None:
    if execute_state.execution_options.get("platform_admin_unscoped"):
        return
    context = get_tenant_context() or execute_state.session.info.get(
        "tenant_context"
    )
    if context is None:
        return

    statement = execute_state.statement
    if execute_state.is_select:
        organization_id = context.organization_id
        statement = statement.options(
            with_loader_criteria(
                User,
                lambda entity: entity.id.in_(
                    select(OrganizationMembership.user_id).where(
                        OrganizationMembership.organization_id
                        == organization_id,
                        OrganizationMembership.is_active.is_(True),
                    )
                ),
                include_aliases=True,
            )
        )
        for model in _TENANT_MODELS:
            organization_id = context.organization_id
            statement = statement.options(
                with_loader_criteria(
                    model,
                    lambda entity: entity.organization_id == organization_id,
                    include_aliases=True,
                )
            )
        for model in _ORG_ID_MODELS:
            organization_id = context.organization_id
            statement = statement.options(
                with_loader_criteria(
                    model,
                    lambda entity: entity.org_id == organization_id,
                    include_aliases=True,
                )
            )
        execute_state.statement = statement
        return

    mapper = execute_state.bind_arguments.get("mapper")
    model = mapper.class_ if mapper is not None else None
    if model is User:
        execute_state.statement = statement.where(
            model.id.in_(
                select(OrganizationMembership.user_id).where(
                    OrganizationMembership.organization_id
                    == context.organization_id,
                    OrganizationMembership.is_active.is_(True),
                )
            )
        )
    elif model in _TENANT_MODELS:
        execute_state.statement = statement.where(
            model.organization_id == context.organization_id
        )
    elif model in _ORG_ID_MODELS:
        execute_state.statement = statement.where(
            model.org_id == context.organization_id
        )


@event.listens_for(Session, "before_flush")
def _assign_tenant_to_new_entities(
    session: Session,
    flush_context: Any,
    instances: Any,
) -> None:
    context = get_tenant_context() or session.info.get("tenant_context")
    for instance in session.new:
        if not isinstance(instance, TenantOwnedMixin):
            continue
        if context is None:
            raise RuntimeError("Tenant context is required to save business data.")
        if (
            instance.organization_id is not None
            and instance.organization_id != context.organization_id
        ):
            raise RuntimeError("Cannot create data for another organization.")
        instance.organization_id = context.organization_id
        if instance.created_by_user_id is None and context.user_id is not None:
            instance.created_by_user_id = context.user_id
    for instance in session.new:
        if not isinstance(instance, _ORG_ID_MODELS):
            continue
        if context is None:
            raise RuntimeError("Tenant context is required to save Gmail data.")
        if instance.org_id is not None and instance.org_id != context.organization_id:
            raise RuntimeError("Cannot create Gmail data for another organization.")
        instance.org_id = context.organization_id

    if context is not None:
        for instance in session.dirty:
            state = inspect(instance)
            if isinstance(instance, TenantOwnedMixin) and (
                state.attrs.organization_id.history.has_changes()
            ):
                raise RuntimeError("Organization ownership cannot be changed.")
            if (
                isinstance(instance, _ORG_ID_MODELS)
                and state.attrs.org_id.history.has_changes()
            ):
                raise RuntimeError("Gmail organization ownership cannot be changed.")
