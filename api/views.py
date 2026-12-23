"""
api/views.py — fixed version.

Changes vs original:
  1. Removed the dead ToolViewSet.search() @action (was shadowed by the explicit
     path("tools/search/") route and never called).
  2. Extracted shared search logic into _run_search() to avoid copy-paste.
  3. All bare `except Exception: pass` replaced with logged warnings.
  4. Minor: typing hints added to helpers.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.http import JsonResponse
from django.utils import timezone
from openai import OpenAI
from rest_framework import status, viewsets
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import (
    action,
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework_simplejwt.authentication import JWTAuthentication

from .authentication import OptionalJWTAuthentication
from .catalog import apply_directory_query
from .directory_columns import DEFAULT_PER_COLUMN, build_directory_columns
from .hygiene.indexability import indexable_queryset
from .hygiene.visibility import publishable_queryset
from .identity import annotate_preferred_agent, exclude_preferred_agent_duplicates
from .models import (
    Category,
    Deal,
    Guide,
    Lab,
    News,
    NewsUpvote,
    Review,
    SearchQuery,
    SiteConfig,
    Tool,
    ToolClick,
    ToolSubmission,
    ToolUsage,
    Workshop,
)
from .permissions import IsStaffOrListingOwnerOrReadOnly, IsStaffOrNotFound
from .serializers import (
    CategorySerializer,
    CommunitySubmittedToolSerializer,
    DealSerializer,
    FounderSurveySerializer,
    FounderToolUpdateSerializer,
    GuideDetailSerializer,
    GuideListSerializer,
    LabDetailSerializer,
    LabListSerializer,
    NewsDetailSerializer,
    NewsletterSubscriptionSerializer,
    NewsListSerializer,
    PricingReportSerializer,
    ReviewSerializer,
    ToolDetailSerializer,
    ToolListSerializer,
    ToolSitemapSerializer,
    ToolSubmissionSerializer,
    TrendingToolSerializer,
    WorkshopDetailSerializer,
    WorkshopListSerializer,
)
from .tool_stats import get_tool_directory_stats

logger = logging.getLogger(__name__)


def _email_code_response(exc):
    return Response(
        {"detail": exc.message, "error": exc.message},
        status=exc.status_code,
    )


def _accept_verified_submission(email, name, challenge_id):
    from .email_otp import consume_tool_submit_code, ensure_verified_submitter_account

    with transaction.atomic():
        consume_tool_submit_code(challenge_id)
        _user, created = ensure_verified_submitter_account(email, name)
    return created


openai_client = OpenAI(api_key=settings.OPENAI_API_KEY)


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------


class CustomPageNumberPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100

    def get_page_size(self, request):
        page_size = super().get_page_size(request)
        logger.debug(
            "Requested page_size: %s, Final: %s",
            request.query_params.get("page_size"),
            page_size,
        )
        return page_size

    def get_paginated_response(self, data):
        response = super().get_paginated_response(data)
        response["X-Page-Size-Used"] = str(self.page_size)
        return response


class SitemapPagination(PageNumberPagination):
    """Large pages of slug + lastmod only. Used by sitemap generators."""

    page_size = 2000
    page_size_query_param = "page_size"
    max_page_size = 5000


# ---------------------------------------------------------------------------
# Shared search helper  (single source of truth)
# ---------------------------------------------------------------------------


def _run_search(query: str):
    """
    Try FAISS semantic search; fall back to icontains text search.
    Always returns a list (never None).
    """
    try:
        from .faiss_search import FAISSSearchService

        service = FAISSSearchService.get_instance()
        results = service.search(query, top_k=20, similarity_threshold=0.3)
        if results is not None:
            logger.debug(
                "FAISS search returned %d results for '%s'", len(results), query
            )
            return results
        logger.info("FAISS index unavailable — falling back to text search.")
    except Exception as e:
        logger.warning("FAISS search error: %s — falling back to text search.", e)

    # Text search fallback
    tools = (
        publishable_queryset()
        .filter(
            Q(name__icontains=query) | Q(description__icontains=query),
        )
        .prefetch_related("categories")[:20]
    )
    logger.debug("Text search fallback: %d results for '%s'", tools.count(), query)
    return ToolListSerializer(tools, many=True).data


# ---------------------------------------------------------------------------
# ViewSets
# ---------------------------------------------------------------------------


class ToolViewSet(viewsets.ModelViewSet):
    queryset = publishable_queryset().prefetch_related(
        "categories", "source_references"
    )
    authentication_classes = [OptionalJWTAuthentication, SessionAuthentication]
    permission_classes = [IsStaffOrListingOwnerOrReadOnly]
    lookup_field = "slug"
    pagination_class = CustomPageNumberPagination

    def get_serializer_class(self):
        if self.action in ("update", "partial_update"):
            user = getattr(self.request, "user", None)
            if user and user.is_authenticated and not user.is_staff:
                return FounderToolUpdateSerializer
            return ToolDetailSerializer
        if self.action in ("retrieve", "create"):
            return ToolDetailSerializer
        return ToolListSerializer

    def get_queryset(self):
        queryset = super().get_queryset()
        category = self.request.query_params.get("category")
        pricing = self.request.query_params.get("pricing")
        pricing_type = self.request.query_params.get("pricing_type")
        featured = self.request.query_params.get("featured")
        startup_friendly = self.request.query_params.get("startup_friendly")
        rated = (self.request.query_params.get("rated") or "").strip().lower()
        track = (self.request.query_params.get("track") or "").strip()
        source = (self.request.query_params.get("source") or "").strip().lower()
        india = (self.request.query_params.get("india") or "").strip().lower()

        if category:
            queryset = queryset.filter(
                Q(categories__slug=category.lower())
                | Q(categories__name__iexact=category)
            )
        if pricing:
            queryset = queryset.filter(pricing_models__contains=[pricing])
        if pricing_type:
            pricing_types = [pt.strip().lower() for pt in pricing_type.split(",")]
            queryset = queryset.filter(pricing_type__in=pricing_types)
        if featured:
            queryset = queryset.filter(is_featured=True)
        if startup_friendly:
            queryset = queryset.filter(startup_friendly=True)
        if track:
            queryset = queryset.filter(track=track)
        if source:
            queryset = queryset.filter(source_references__source=source)
        if india in {"1", "true", "yes"}:
            queryset = queryset.filter(
                Q(tags__contains=["india"]) | Q(pricing_has_india_plan=True)
            )
        if rated == "provisional":
            queryset = queryset.filter(
                criteria_completed__gte=6, criteria_completed__lt=10
            )
        elif rated == "rated":
            queryset = queryset.filter(criteria_completed=10)

        queryset = apply_directory_query(queryset, self.request.query_params)
        return annotate_preferred_agent(queryset).distinct()

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        Tool.objects.filter(pk=instance.pk).update(views_count=F("views_count") + 1)
        instance.refresh_from_db()
        serializer = self.get_serializer(instance)
        return Response(serializer.data)

    # NOTE: The search @action has been removed.
    # The canonical search endpoint is the standalone `search_tools` view at
    # POST /tools/search/ — registered explicitly in urls.py before the router.
    # Having both caused the @action to be permanently shadowed and never called.


class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Category.objects.all()
    serializer_class = CategorySerializer
    permission_classes = [AllowAny]


class ReviewViewSet(viewsets.ModelViewSet):
    queryset = Review.objects.all()
    serializer_class = ReviewSerializer
    permission_classes = [AllowAny]
    authentication_classes = [JWTAuthentication]

    def get_queryset(self):
        queryset = Review.objects.all()
        tool_id = self.request.query_params.get("tool_id")
        if tool_id:
            queryset = queryset.filter(tool_id=tool_id)
        return queryset.order_by("-created_at")

    def create(self, request, *args, **kwargs):
        from .recaptcha import verify_recaptcha

        recaptcha_token = request.data.get("recaptcha_token")
        if recaptcha_token:
            result = verify_recaptcha(recaptcha_token, action="write_review")
            if not result["success"]:
                return Response(
                    {"error": result["error"], "recaptcha_failed": True},
                    status=status.HTTP_403_FORBIDDEN,
                )
        return super().create(request, *args, **kwargs)


class DealViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Deal.objects.filter(is_active=True).order_by(
        "-featured_deal", "-created_at"
    )
    serializer_class = DealSerializer
    permission_classes = [AllowAny]


class NewsViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = (
        News.objects.filter(is_published=True)
        .prefetch_related("related_tools")
        .order_by("-published_at")
    )
    permission_classes = [AllowAny]
    lookup_field = "slug"

    def get_serializer_class(self):
        if self.action == "retrieve":
            return NewsDetailSerializer
        return NewsListSerializer

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        News.objects.filter(pk=instance.pk).update(views_count=F("views_count") + 1)
        instance.refresh_from_db()
        serializer = self.get_serializer(instance)
        return Response(serializer.data)


# ---------------------------------------------------------------------------
# Standalone function-based views
# ---------------------------------------------------------------------------


@api_view(["POST"])
@permission_classes([AllowAny])
@authentication_classes([JWTAuthentication])
def subscribe_newsletter(request):
    from .recaptcha import verify_recaptcha

    recaptcha_token = request.data.get("recaptcha_token")
    if recaptcha_token:
        result = verify_recaptcha(recaptcha_token, action="newsletter_subscribe")
        if not result["success"]:
            return Response(
                {"error": result["error"], "recaptcha_failed": True},
                status=status.HTTP_403_FORBIDDEN,
            )

    serializer = NewsletterSubscriptionSerializer(data=request.data)
    if serializer.is_valid():
        try:
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except Exception as e:
            if "unique" in str(e).lower():
                return Response(
                    {"error": "Email already subscribed"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            logger.error("Newsletter subscribe error: %s", e)
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class ToolSubmissionViewSet(viewsets.ModelViewSet):
    queryset = ToolSubmission.objects.all().order_by("-created_at")
    serializer_class = ToolSubmissionSerializer
    authentication_classes = [OptionalJWTAuthentication, SessionAuthentication]
    permission_classes = [IsStaffOrNotFound]

    def initialize_request(self, request, *args, **kwargs):
        # Authenticators run before the action is normally set. Public posts
        # must skip session auth, which rejects a cross-origin form that has
        # no CSRF cookie.
        method = request.method.lower()
        if method == "options":
            self.action = "metadata"
        else:
            self.action = self.action_map.get(method)
        return super().initialize_request(request, *args, **kwargs)

    def get_authenticators(self):
        if self.action in ("create", "request_email_code"):
            return [OptionalJWTAuthentication()]
        return super().get_authenticators()

    def get_permissions(self):
        # Public tool-submit form may request an email code and create a
        # submission. Listing, editing, and approving are staff-only.
        if self.action in ("create", "request_email_code"):
            return [AllowAny()]
        return [IsStaffOrNotFound()]

    def get_queryset(self):
        queryset = super().get_queryset()
        status_filter = self.request.query_params.get("status")
        if status_filter:
            queryset = queryset.filter(status=status_filter)
        return queryset

    def create(self, request, *args, **kwargs):
        from datetime import timedelta

        from django.utils import timezone

        from .discovery.sources import canonicalize_http_url
        from .email_otp import EmailCodeError, match_tool_submit_code, normalize_email
        from .recaptcha import verify_recaptcha
        from .submission_enrichment import schedule_submission_enrichment

        recaptcha_token = request.data.get("recaptcha_token")
        if recaptcha_token:
            result = verify_recaptcha(recaptcha_token, action="submit_tool")
            if not result["success"]:
                return Response(
                    {"error": result["error"], "recaptcha_failed": True},
                    status=status.HTTP_403_FORBIDDEN,
                )

        website = canonicalize_http_url(request.data.get("website") or "")
        if not website:
            return Response(
                {"website": ["Enter a public http(s) product URL."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            email = normalize_email(request.data.get("submitter_email"))
            challenge = match_tool_submit_code(
                email, request.data.get("email_code") or ""
            )
        except EmailCodeError as exc:
            return _email_code_response(exc)
        existing = (
            ToolSubmission.objects.filter(
                website__iexact=website.rstrip("/"),
                submitter_email__iexact=email,
                created_at__gte=timezone.now() - timedelta(days=30),
            )
            .order_by("-created_at")
            .first()
        )
        if existing is None:
            existing = (
                ToolSubmission.objects.filter(
                    website__iexact=website,
                    submitter_email__iexact=email,
                    created_at__gte=timezone.now() - timedelta(days=30),
                )
                .order_by("-created_at")
                .first()
            )
        if existing:
            created = _accept_verified_submission(
                email, existing.submitter_name, challenge.pk
            )
            payload = ToolSubmissionSerializer(existing).data
            payload["account_created"] = created
            payload["email_verified"] = True
            return Response(payload, status=status.HTTP_200_OK)

        data = request.data.copy()
        data["website"] = website
        data["submitter_email"] = email
        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                self.perform_create(serializer)
                created = _accept_verified_submission(
                    email,
                    serializer.validated_data.get("submitter_name") or "",
                    challenge.pk,
                )
        except EmailCodeError as exc:
            return _email_code_response(exc)
        schedule_submission_enrichment(serializer.instance.pk)
        serializer.instance.refresh_from_db()
        payload = serializer.data
        payload["account_created"] = created
        payload["email_verified"] = True
        return Response(payload, status=status.HTTP_201_CREATED)

    @action(
        detail=False,
        methods=["post"],
        url_path="request-email-code",
        permission_classes=[AllowAny],
    )
    def request_email_code(self, request):
        from .email_otp import EmailCodeError, issue_tool_submit_code
        from .recaptcha import verify_recaptcha

        recaptcha_token = request.data.get("recaptcha_token")
        if recaptcha_token:
            result = verify_recaptcha(recaptcha_token, action="verify_submitter_email")
            if not result["success"]:
                return Response(
                    {
                        "error": result["error"],
                        "detail": result["error"],
                        "recaptcha_failed": True,
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )
        try:
            expires_in = issue_tool_submit_code(
                request.data.get("email") or request.data.get("submitter_email") or "",
                ip_address=get_client_ip(request),
            )
        except EmailCodeError as exc:
            return _email_code_response(exc)
        return Response({"detail": "Verification code sent.", "expires_in": expires_in})


@api_view(["GET"])
@permission_classes([AllowAny])
def health_check(request):
    return Response({"status": "ok", "message": "API is running"})


@api_view(["POST"])
@permission_classes([AllowAny])
@authentication_classes([JWTAuthentication])
def search_tools(request):
    """
    POST /tools/search/
    Body: {"query": "..."}

    Uses FAISS semantic search with text search fallback.
    This is the single canonical search endpoint.
    """
    query = request.data.get("query", "").strip()
    logger.debug("Search query: '%s'", query)
    if not query:
        return Response([])
    return Response(_run_search(query))


@api_view(["POST"])
@permission_classes([IsStaffOrNotFound])
@authentication_classes([OptionalJWTAuthentication, SessionAuthentication])
def add_tool(request):
    serializer = ToolDetailSerializer(data=request.data)
    if serializer.is_valid():
        tool = serializer.save()
        return Response(ToolDetailSerializer(tool).data, status=status.HTTP_201_CREATED)
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


@api_view(["POST"])
@permission_classes([AllowAny])
def submit_founder_survey(request):
    serializer = FounderSurveySerializer(data=request.data)
    if serializer.is_valid():
        ip = request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[
            0
        ].strip() or request.META.get("REMOTE_ADDR")
        try:
            serializer.save(ip_address=ip or None)
        except Exception:
            serializer.save(ip_address=None)
        return Response({"status": "ok"}, status=status.HTTP_201_CREATED)
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


@api_view(["POST"])
@permission_classes([IsStaffOrNotFound])
@authentication_classes([OptionalJWTAuthentication, SessionAuthentication])
def sync_lacreme(request):
    from .lacreme_scraper import run

    scraped_tools = run()
    existing_names = set(Tool.objects.values_list("name", flat=True))
    added = 0
    skipped = 0

    for t in scraped_tools:
        name = t.get("name")
        if not name or name in existing_names:
            skipped += 1
            continue
        try:
            Tool.objects.create(
                name=name,
                short_description=t.get("short_description", ""),
                logo_url=t.get("logo_url", ""),
                website=t.get("website", ""),
                rating=0,
                review_count=0,
                verified=False,
            )
            added += 1
            existing_names.add(name)
        except IntegrityError:
            skipped += 1

    return JsonResponse(
        {
            "status": "success",
            "scraped": len(scraped_tools),
            "added": added,
            "skipped": skipped,
        }
    )


def get_client_ip(request) -> str:
    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        return x_forwarded_for.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "")


@api_view(["POST"])
@permission_classes([AllowAny])
@authentication_classes([JWTAuthentication])
def track_tool_usage(request):
    tool_id = request.data.get("tool_id")
    session_id = request.data.get("session_id", "")

    if not tool_id:
        return Response(
            {"error": "tool_id is required"}, status=status.HTTP_400_BAD_REQUEST
        )
    try:
        tool = Tool.objects.get(id=tool_id, is_active=True)
    except Tool.DoesNotExist:
        return Response({"error": "Tool not found"}, status=status.HTTP_404_NOT_FOUND)

    usage = ToolUsage.objects.create(
        tool=tool,
        user=request.user if request.user.is_authenticated else None,
        session_id=session_id,
        ip_address=get_client_ip(request),
    )
    return Response(
        {"message": "Usage tracked", "id": usage.id}, status=status.HTTP_201_CREATED
    )


@api_view(["POST"])
@permission_classes([AllowAny])
@authentication_classes([JWTAuthentication])
def track_tool_click(request):
    tool_id = request.data.get("tool_id")
    action = request.data.get("action")
    session_id = request.data.get("session_id", "")
    referrer = request.data.get("referrer", "")

    if not tool_id or not action:
        return Response(
            {"error": "tool_id and action are required"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    valid_actions = [choice[0] for choice in ToolClick.ACTION_CHOICES]
    if action not in valid_actions:
        return Response(
            {"error": f"Invalid action. Must be one of: {valid_actions}"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        tool = Tool.objects.get(id=tool_id, is_active=True)
    except Tool.DoesNotExist:
        return Response({"error": "Tool not found"}, status=status.HTTP_404_NOT_FOUND)

    from .engagement import looks_like_automation

    internal = request.headers.get("X-One9-Internal") == "1" or (
        request.user.is_authenticated and request.user.is_staff
    )
    click = ToolClick.objects.create(
        tool=tool,
        action=action,
        user=request.user if request.user.is_authenticated else None,
        session_id=session_id,
        ip_address=get_client_ip(request),
        referrer=referrer,
        surface=(request.data.get("surface") or "")[:64],
        query_id=(request.data.get("query_id") or "")[:64],
        campaign=(request.data.get("campaign") or "")[:128],
        counts_for_ranking=not looks_like_automation(
            request.META.get("HTTP_USER_AGENT", ""), internal
        ),
    )
    return Response(
        {"message": "Click tracked", "id": click.id}, status=status.HTTP_201_CREATED
    )


@api_view(["POST"])
@permission_classes([AllowAny])
@authentication_classes([JWTAuthentication])
def track_catalog_event(request):
    """Single collector for discovery events. Navigation must not depend on it."""
    from .engagement import record_catalog_event

    internal = request.headers.get("X-One9-Internal") == "1" or (
        request.user.is_authenticated and request.user.is_staff
    )
    try:
        event, created = record_catalog_event(
            payload=request.data,
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
            internal=internal,
        )
    except ValueError as exc:
        return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(
        {
            "id": event.id,
            "event_id": str(event.event_id),
            "created": created,
            "counts_for_ranking": event.counts_for_ranking,
        },
        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
    )


@api_view(["GET"])
@permission_classes([AllowAny])
def submission_status(request):
    from .submission_enrichment import submission_requirements

    token = (request.query_params.get("token") or "").strip()
    if not token:
        return Response(
            {"detail": "token is required"}, status=status.HTTP_400_BAD_REQUEST
        )
    submission = ToolSubmission.objects.filter(public_token=token).first()
    if submission is None:
        return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
    return Response(
        {
            "name": submission.name,
            "moderation_status": submission.status,
            "enrichment_status": submission.enrichment_status,
            "facts_verified": False,
            "verification_note": (
                "Moderation publishes the listing. It is not a hands-on review "
                "or a check of every pricing and license claim."
            ),
            "missing": submission_requirements(submission),
            "created_at": submission.created_at,
        }
    )


@api_view(["POST"])
@permission_classes([AllowAny])
@authentication_classes([JWTAuthentication])
def track_search_query(request):
    query = request.data.get("query", "")
    session_id = request.data.get("session_id", "")
    results_count = request.data.get("results_count", 0)
    filters = request.data.get("filters", {})

    if not query:
        return Response(
            {"error": "query is required"}, status=status.HTTP_400_BAD_REQUEST
        )

    search = SearchQuery.objects.create(
        query=query,
        user=request.user if request.user.is_authenticated else None,
        session_id=session_id,
        ip_address=get_client_ip(request),
        results_count=results_count,
        filters=filters,
    )
    return Response(
        {"message": "Search tracked", "id": search.id}, status=status.HTTP_201_CREATED
    )


@api_view(["GET"])
@permission_classes([AllowAny])
def tool_sitemap(request):
    """Indexable publishable tool slugs + lastmod for the public XML sitemap.

    Thin stubs stay in the directory (and noindex on the page) but are omitted
    here so Googlebot is not asked to index URLs we mark noindex.
    Pass include_thin=1 to restore the full publishable set (ops/debug).
    """
    include_thin = request.query_params.get("include_thin") in ("1", "true", "yes")
    base = publishable_queryset() if include_thin else indexable_queryset()
    queryset = exclude_preferred_agent_duplicates(base).order_by("id")
    paginator = SitemapPagination()
    page = paginator.paginate_queryset(queryset, request)
    serializer = ToolSitemapSerializer(page, many=True)
    return paginator.get_paginated_response(serializer.data)


@api_view(["GET"])
@permission_classes([AllowAny])
def news_sitemap(request):
    """Published news slugs + lastmod for the public XML sitemap."""
    queryset = (
        News.objects.filter(is_published=True)
        .only("slug", "updated_at", "published_at")
        .order_by("id")
    )
    paginator = SitemapPagination()
    page = paginator.paginate_queryset(queryset, request)
    rows = [
        {
            "slug": row.slug,
            "updated_at": row.updated_at,
            "published_at": row.published_at,
        }
        for row in page
    ]
    return paginator.get_paginated_response(rows)


@api_view(["GET"])
@permission_classes([AllowAny])
def trending_tools(request):
    days = int(request.query_params.get("days", 7))
    limit = int(request.query_params.get("limit", 10))
    since = timezone.now() - timedelta(days=days)

    tools = (
        publishable_queryset()
        .annotate(
            usage_count=Count(
                "usages", filter=Q(usages__created_at__gte=since), distinct=True
            ),
            click_count=Count(
                "clicks",
                filter=Q(
                    clicks__created_at__gte=since,
                    clicks__counts_for_ranking=True,
                    clicks__action="visit_tool",
                ),
                distinct=True,
            ),
        )
        .order_by("-usage_count", "-click_count", "-views_count")[:limit]
    )

    return Response(TrendingToolSerializer(tools, many=True).data)


@api_view(["GET"])
@permission_classes([AllowAny])
def community_submitted_tools(request):
    """Homepage carousel: tools submitted by founders (approved submissions)."""
    from .hygiene.visibility import row_is_publishable
    from .submission_mail import community_submission_queryset

    try:
        limit = int(request.query_params.get("limit", 160))
    except (TypeError, ValueError):
        limit = 160
    limit = max(1, min(limit, 300))

    tools = []
    seen: set[int] = set()
    # Over-fetch a bit in case some linked tools are unpublished.
    for submission in community_submission_queryset()[: limit * 3]:
        tool = submission.approved_tool
        if tool is None or tool.id in seen:
            continue
        if not row_is_publishable(tool):
            continue
        tool.submitted_at = submission.created_at
        tools.append(tool)
        seen.add(tool.id)
        if len(tools) >= limit:
            break

    return Response(CommunitySubmittedToolSerializer(tools, many=True).data)


@api_view(["GET"])
@permission_classes([AllowAny])
def tool_directory_stats(request):
    """Live directory totals — the same count the paginated listing uses."""
    return Response(get_tool_directory_stats())


@api_view(["GET"])
@permission_classes([AllowAny])
def tool_directory_columns(request):
    """Two-column directory payload: AI Tools | Open Source.

    Frontend: render ``columns`` as two lanes. Page more with each
    column's ``list_path`` (``?track=ai_tool`` / ``?track=open_source``).
    """
    try:
        per_column = int(request.query_params.get("per_column") or DEFAULT_PER_COLUMN)
    except (TypeError, ValueError):
        per_column = DEFAULT_PER_COLUMN
    per_column = max(1, min(per_column, 48))
    return Response(build_directory_columns(per_column=per_column))


@api_view(["GET"])
@permission_classes([AllowAny])
def tool_usage_count(request, tool_id):
    try:
        tool = Tool.objects.get(id=tool_id, is_active=True)
    except Tool.DoesNotExist:
        return Response({"error": "Tool not found"}, status=status.HTTP_404_NOT_FOUND)

    usage_count = ToolUsage.objects.filter(tool=tool).count()
    return Response(
        {"tool_id": tool_id, "tool_name": tool.name, "usage_count": usage_count}
    )


@api_view(["POST"])
@permission_classes([AllowAny])
@authentication_classes([JWTAuthentication])
def upvote_news(request, news_id):
    try:
        news = News.objects.get(id=news_id, is_published=True)
    except News.DoesNotExist:
        return Response({"error": "News not found"}, status=status.HTTP_404_NOT_FOUND)

    user = request.user if request.user.is_authenticated else None
    session_id = request.headers.get("X-Session-ID", "") or request.data.get(
        "session_id", ""
    )
    ip_address = get_client_ip(request)

    if not user and not session_id:
        return Response(
            {"error": "Either login or provide X-Session-ID header"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        if user:
            upvote, created = NewsUpvote.objects.get_or_create(
                news=news, user=user, defaults={"ip_address": ip_address}
            )
        else:
            upvote, created = NewsUpvote.objects.get_or_create(
                news=news,
                session_id=session_id,
                defaults={"ip_address": ip_address},
            )

        if created:
            News.objects.filter(pk=news.pk).update(upvote_count=F("upvote_count") + 1)
            news.refresh_from_db()
            return Response(
                {
                    "message": "Upvoted successfully",
                    "upvote_count": news.upvote_count,
                    "has_upvoted": True,
                },
                status=status.HTTP_201_CREATED,
            )
        return Response(
            {
                "message": "Already upvoted",
                "upvote_count": news.upvote_count,
                "has_upvoted": True,
            },
            status=status.HTTP_200_OK,
        )
    except IntegrityError:
        return Response(
            {"error": "Already upvoted", "has_upvoted": True},
            status=status.HTTP_400_BAD_REQUEST,
        )


@api_view(["DELETE"])
@permission_classes([AllowAny])
@authentication_classes([JWTAuthentication])
def remove_upvote_news(request, news_id):
    try:
        news = News.objects.get(id=news_id, is_published=True)
    except News.DoesNotExist:
        return Response({"error": "News not found"}, status=status.HTTP_404_NOT_FOUND)

    user = request.user if request.user.is_authenticated else None
    session_id = request.headers.get("X-Session-ID", "") or request.data.get(
        "session_id", ""
    )

    if not user and not session_id:
        return Response(
            {"error": "Either login or provide X-Session-ID header"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if user:
        deleted, _ = NewsUpvote.objects.filter(news=news, user=user).delete()
    else:
        deleted, _ = NewsUpvote.objects.filter(
            news=news, session_id=session_id
        ).delete()

    if deleted:
        News.objects.filter(pk=news.pk).update(upvote_count=F("upvote_count") - 1)
        news.refresh_from_db()
        return Response(
            {
                "message": "Upvote removed",
                "upvote_count": max(0, news.upvote_count),
                "has_upvoted": False,
            }
        )
    return Response(
        {
            "message": "No upvote to remove",
            "upvote_count": news.upvote_count,
            "has_upvoted": False,
        }
    )


@api_view(["GET"])
@permission_classes([AllowAny])
def pricing_config(request):
    config_keys = ["EXCHANGE_RATE_USD_INR", "EXCHANGE_RATE_UPDATED", "GST_RATE"]
    configs = SiteConfig.objects.filter(key__in=config_keys)
    config_dict = {c.key: c.value for c in configs}

    return Response(
        {
            "exchange_rate": float(config_dict.get("EXCHANGE_RATE_USD_INR", "83.5")),
            "exchange_rate_updated": config_dict.get(
                "EXCHANGE_RATE_UPDATED", "2026-03-01"
            ),
            "gst_rate": float(config_dict.get("GST_RATE", "0.18")),
        }
    )


@api_view(["POST"])
@permission_classes([AllowAny])
def report_pricing(request, tool_slug):
    try:
        tool = Tool.objects.get(slug=tool_slug, is_active=True)
    except Tool.DoesNotExist:
        return Response({"error": "Tool not found"}, status=status.HTTP_404_NOT_FOUND)

    serializer = PricingReportSerializer(
        data={
            "tool": tool.id,
            "reported_by_email": request.data.get("email", ""),
            "session_id": request.data.get("session_id", ""),
            "message": request.data.get("message", ""),
        }
    )
    if serializer.is_valid():
        serializer.save()
        return Response(
            {"message": "Thank you for reporting. We will review this shortly."},
            status=status.HTTP_201_CREATED,
        )
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


# ---------------------------------------------------------------------------
# Learning Content ViewSets
# ---------------------------------------------------------------------------


class LearningContentViewSetMixin:
    permission_classes = [AllowAny]
    lookup_field = "slug"
    pagination_class = CustomPageNumberPagination

    def get_queryset(self):
        queryset = super().get_queryset()
        difficulty = self.request.query_params.get("difficulty")
        category = self.request.query_params.get("category")
        audience = self.request.query_params.get("audience")
        pricing = self.request.query_params.get("pricing")
        featured = self.request.query_params.get("featured")
        tool = self.request.query_params.get("tool")

        if difficulty:
            queryset = queryset.filter(difficulty=difficulty)
        if category:
            queryset = queryset.filter(category=category)
        if audience:
            queryset = queryset.filter(audience=audience)
        if pricing:
            queryset = queryset.filter(pricing=pricing)
        if featured:
            queryset = queryset.filter(is_featured=True)
        if tool:
            queryset = queryset.filter(
                Q(tools_used__slug=tool) | Q(tools_used__name__iexact=tool)
            ).distinct()
        return queryset

    @action(detail=False, methods=["get"])
    def filters(self, request):
        from .models import LearningContent

        return Response(
            {
                "difficulty": [
                    {"value": k, "label": v}
                    for k, v in LearningContent.DIFFICULTY_CHOICES
                ],
                "category": [
                    {"value": k, "label": v}
                    for k, v in LearningContent.CATEGORY_CHOICES
                ],
                "audience": [
                    {"value": k, "label": v}
                    for k, v in LearningContent.AUDIENCE_CHOICES
                ],
                "pricing": [
                    {"value": k, "label": v} for k, v in LearningContent.PRICING_CHOICES
                ],
            }
        )


class GuideViewSet(LearningContentViewSetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = Guide.objects.filter(is_published=True).prefetch_related("tools_used")

    def get_serializer_class(self):
        if self.action == "retrieve":
            return GuideDetailSerializer
        return GuideListSerializer


class LabViewSet(LearningContentViewSetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = Lab.objects.filter(is_published=True).prefetch_related("tools_used")

    def get_serializer_class(self):
        if self.action == "retrieve":
            return LabDetailSerializer
        return LabListSerializer


class WorkshopViewSet(LearningContentViewSetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = Workshop.objects.filter(is_published=True).prefetch_related("tools_used")

    def get_serializer_class(self):
        if self.action == "retrieve":
            return WorkshopDetailSerializer
        return WorkshopListSerializer
