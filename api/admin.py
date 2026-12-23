from django.contrib import admin
from django_summernote.admin import SummernoteModelAdmin
from import_export import resources
from import_export.admin import ImportExportActionModelAdmin, ImportExportModelAdmin

from .models import (
    CatalogEvent,
    Category,
    Deal,
    DiscoveryRun,
    ExternalToolCandidate,
    FintechCheck,
    FintechEvidencePage,
    FintechRating,
    FounderSurvey,
    Guide,
    JobStack,
    Lab,
    News,
    NewsletterSubscription,
    NewsUpvote,
    PricingReport,
    Review,
    ServiceInquiry,
    SiteConfig,
    Tool,
    ToolFact,
    ToolSource,
    ToolSubmission,
    User,
    UserFavorite,
    Workshop,
)
from .pipeline_models import (
    NewsDraft,
    PipelineConfig,
    PipelineRun,
    PublishedArticle,
    QualifiedNewsItem,
    ScrapedItem,
)


class ToolResource(resources.ModelResource):
    class Meta:
        model = Tool
        exclude = ("embedding",)


class ReviewResource(resources.ModelResource):
    class Meta:
        model = Review


class DealResource(resources.ModelResource):
    class Meta:
        model = Deal


class NewsletterResource(resources.ModelResource):
    class Meta:
        model = NewsletterSubscription


class UserResource(resources.ModelResource):
    """Export users for SES campaigns (email, name, startup flags)."""

    class Meta:
        model = User
        fields = (
            "id",
            "email",
            "username",
            "first_name",
            "last_name",
            "is_startup",
            "startup_name",
            "user_role",
            "is_active",
            "date_joined",
            "last_login",
            "email_verified_at",
        )
        export_order = fields


@admin.register(User)
class UserAdmin(ImportExportActionModelAdmin):
    """Import/Export buttons + 'Export selected …' in the Action dropdown."""

    resource_class = UserResource
    list_display = [
        "email",
        "username",
        "first_name",
        "last_name",
        "is_startup",
        "is_active",
        "email_verified_at",
    ]
    search_fields = ["email", "username"]
    list_filter = ["is_startup", "is_active"]


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ["name", "slug", "created_at"]
    prepopulated_fields = {"slug": ("name",)}


@admin.register(Tool)
class ToolAdmin(ImportExportModelAdmin):
    resource_class = ToolResource
    list_display = [
        "name",
        "track",
        "criteria_completed",
        "overall_score",
        "rating",
        "review_count",
        "is_featured",
        "startup_friendly",
        "is_active",
    ]
    list_filter = [
        "is_active",
        "is_featured",
        "verified",
        "startup_friendly",
        "track",
        "categories",
    ]
    search_fields = ["name", "description", "tags"]
    filter_horizontal = ["categories"]
    raw_id_fields = ["alternatives"]
    exclude = ["embedding"]


@admin.register(DiscoveryRun)
class DiscoveryRunAdmin(admin.ModelAdmin):
    list_display = ["created_at", "run_type", "status", "tool_name", "url"]
    list_filter = ["run_type", "status", "created_at"]
    search_fields = ["tool_name", "url", "reasons"]
    readonly_fields = [
        "run_type",
        "tool_name",
        "url",
        "status",
        "reasons",
        "created_at",
    ]
    ordering = ["-created_at"]


@admin.register(ExternalToolCandidate)
class ExternalToolCandidateAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "source",
        "status",
        "linked_tool",
        "discovered_at",
    ]
    list_filter = ["source", "status", "discovered_at"]
    search_fields = ["name", "source_url", "official_url", "external_id"]
    readonly_fields = [
        "source",
        "external_id",
        "source_url",
        "name",
        "payload",
        "content_hash",
        "linked_tool",
        "discovered_at",
        "updated_at",
    ]
    actions = ["approve_candidates", "reject_candidates"]

    @admin.action(description="Approve selected candidates")
    def approve_candidates(self, request, queryset):
        from .discovery.pipeline import approve_external_candidate

        published = failed = 0
        for candidate in queryset:
            try:
                approve_external_candidate(candidate)
                published += 1
            except Exception as exc:
                failed += 1
                candidate.status = ExternalToolCandidate.STATUS_ERROR
                candidate.review_notes = str(exc)
                candidate.save(update_fields=["status", "review_notes", "updated_at"])
        if published:
            self.message_user(request, f"Approved {published} candidate(s).")
        if failed:
            self.message_user(
                request, f"{failed} candidate(s) failed approval.", level="error"
            )

    @admin.action(description="Reject selected candidates")
    def reject_candidates(self, request, queryset):
        updated = queryset.exclude(
            status=ExternalToolCandidate.STATUS_PUBLISHED
        ).update(status=ExternalToolCandidate.STATUS_REJECTED)
        self.message_user(request, f"Rejected {updated} candidate(s).")


@admin.register(ToolSource)
class ToolSourceAdmin(admin.ModelAdmin):
    list_display = ["tool", "source", "label", "observed_at"]
    list_filter = ["source", "observed_at"]
    search_fields = ["tool__name", "url", "external_id", "label"]
    raw_id_fields = ["tool"]


@admin.register(ToolFact)
class ToolFactAdmin(admin.ModelAdmin):
    list_display = [
        "tool",
        "field_name",
        "source_name",
        "confidence",
        "observed_at",
    ]
    list_filter = ["field_name", "source_name", "observed_at"]
    search_fields = ["tool__name", "field_name", "source_url"]
    raw_id_fields = ["tool"]
    readonly_fields = ["created_at", "updated_at"]


@admin.register(Review)
class ReviewAdmin(ImportExportModelAdmin):
    resource_class = ReviewResource
    list_display = ["tool", "user_name", "rating", "created_at"]
    list_filter = ["rating", "verified_purchase"]
    search_fields = ["user_name", "title", "comment"]


@admin.register(Deal)
class DealAdmin(ImportExportModelAdmin):
    resource_class = DealResource
    list_display = [
        "tool",
        "offer_title",
        "discount_percentage",
        "expiry_date",
        "claims_count",
        "featured_deal",
        "is_active",
    ]
    list_filter = ["featured_deal", "is_active", "expiry_date"]
    search_fields = ["tool__name", "offer_title"]
    readonly_fields = ["claims_count", "created_at", "updated_at"]


@admin.register(News)
class NewsAdmin(SummernoteModelAdmin):
    summernote_fields = ("content",)
    list_display = [
        "title",
        "author",
        "category",
        "reading_time",
        "upvote_count",
        "views_count",
        "is_published",
        "is_featured",
        "published_at",
    ]
    list_filter = ["is_published", "is_featured", "category"]
    search_fields = ["title", "content", "excerpt"]
    prepopulated_fields = {"slug": ("title",)}
    raw_id_fields = ["related_tools"]
    readonly_fields = [
        "reading_time",
        "views_count",
        "upvote_count",
        "created_at",
        "updated_at",
    ]


@admin.register(NewsletterSubscription)
class NewsletterSubscriptionAdmin(ImportExportModelAdmin):
    resource_class = NewsletterResource
    list_display = ["email", "source", "is_active", "created_at"]
    list_filter = ["is_active", "source"]


@admin.register(ToolSubmission)
class ToolSubmissionAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "submitter_name",
        "submitter_email",
        "status",
        "enrichment_status",
        "listed_email_sent_at",
        "created_at",
    ]
    list_filter = ["status", "enrichment_status", "created_at", "listed_email_sent_at"]
    search_fields = ["name", "submitter_email", "submitter_name"]
    readonly_fields = [
        "enriched_data",
        "created_at",
        "updated_at",
        "listed_email_sent_at",
        "public_token",
        "enrichment_status",
        "enrichment_attempts",
        "enrichment_error",
    ]
    filter_horizontal = ["categories"]
    actions = ["approve_submissions", "send_listed_notification"]

    def approve_submissions(self, request, queryset):
        from .submission_publish import email_listed_submission

        created_count = 0
        updated_count = 0
        failed = 0
        for submission in queryset.filter(status="pending"):
            try:
                _tool, created = submission.approve_and_create_tool()
                email_listed_submission(submission)
                if created:
                    created_count += 1
                else:
                    updated_count += 1
            except Exception as e:
                failed += 1
                self.message_user(
                    request,
                    f"Failed to approve '{submission.name}': {e}",
                    level="error",
                )
        parts = []
        if created_count:
            parts.append(f"{created_count} new tool(s) created")
        if updated_count:
            parts.append(f"{updated_count} existing tool(s) updated")
        if parts:
            self.message_user(request, f"Approved: {', '.join(parts)}.")
        if not parts and not failed:
            self.message_user(
                request, "No pending submissions in the selection.", level="warning"
            )

    approve_submissions.short_description = "Approve selected submissions"

    def send_listed_notification(self, request, queryset):
        from .submission_mail import send_listed_email

        sent = 0
        skipped = 0
        for submission in queryset.filter(
            status="approved", approved_tool__isnull=False
        ):
            if submission.listed_email_sent_at:
                skipped += 1
                continue
            try:
                if send_listed_email(submission):
                    sent += 1
            except Exception as e:
                self.message_user(
                    request,
                    f"Failed to email '{submission.submitter_email}': {e}",
                    level="error",
                )
        self.message_user(
            request,
            f"Listed emails sent: {sent}. Already sent (skipped): {skipped}.",
        )

    send_listed_notification.short_description = (
        "Email submitters that their tool is listed (skip already sent)"
    )


@admin.register(FounderSurvey)
class FounderSurveyAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "startup",
        "stage",
        "area",
        "pain_score",
        "willingness_to_pay",
        "created_at",
    ]
    list_filter = ["stage", "area", "willingness_to_pay", "pain_score"]
    search_fields = ["name", "startup", "contact", "time_wasting_task"]
    readonly_fields = ["created_at", "ip_address"]
    ordering = ["-created_at"]


admin.site.register(UserFavorite)


@admin.register(JobStack)
class JobStackAdmin(admin.ModelAdmin):
    list_display = ["public_id", "title", "source", "created_at"]
    list_filter = ["source", "created_at"]
    search_fields = ["public_id", "query", "title"]
    readonly_fields = ["public_id", "created_at", "updated_at"]
    ordering = ["-created_at"]


@admin.register(SiteConfig)
class SiteConfigAdmin(admin.ModelAdmin):
    list_display = ["key", "value", "updated_at"]
    search_fields = ["key", "description"]
    readonly_fields = ["updated_at"]


@admin.register(PricingReport)
class PricingReportAdmin(admin.ModelAdmin):
    list_display = [
        "tool",
        "reported_by_email",
        "is_resolved",
        "created_at",
    ]
    list_filter = ["is_resolved", "created_at"]
    search_fields = ["tool__name", "reported_by_email", "message"]
    readonly_fields = ["created_at"]
    raw_id_fields = ["tool"]


# Pipeline Models Admin
@admin.register(ScrapedItem)
class ScrapedItemAdmin(admin.ModelAdmin):
    list_display = [
        "title",
        "source",
        "status",
        "scraped_at",
        "scrape_batch_id",
    ]
    list_filter = ["source", "status", "scraped_at"]
    search_fields = ["title", "description", "source_url"]
    readonly_fields = ["content_hash", "scraped_at", "processed_at"]
    date_hierarchy = "scraped_at"


@admin.register(QualifiedNewsItem)
class QualifiedNewsItemAdmin(admin.ModelAdmin):
    list_display = [
        "get_title",
        "relevance_score",
        "founder_relevance",
        "practical_impact",
        "novelty_score",
        "status",
        "created_at",
    ]
    list_filter = ["status", "scoring_model", "created_at"]
    search_fields = ["scraped_item__title", "scoring_rationale"]
    readonly_fields = ["created_at", "updated_at"]
    raw_id_fields = ["scraped_item"]

    def get_title(self, obj):
        return obj.scraped_item.title[:50]

    get_title.short_description = "Title"


@admin.register(NewsDraft)
class NewsDraftAdmin(SummernoteModelAdmin):
    summernote_fields = ("content",)
    list_display = [
        "title",
        "category",
        "status",
        "scheduled_for",
        "created_at",
    ]
    list_filter = ["status", "category", "created_at"]
    search_fields = ["title", "content", "excerpt"]
    prepopulated_fields = {"slug": ("title",)}
    readonly_fields = ["created_at", "updated_at", "published_at"]
    raw_id_fields = ["qualified_item"]
    actions = ["publish_drafts"]

    def publish_drafts(self, request, queryset):
        """Publish selected drafts to the News model."""
        from .pipeline_engine import PipelineEngine
        from .pipeline_models import PipelineConfig

        if not PipelineConfig.is_publishing_enabled():
            self.message_user(
                request,
                "Publishing is disabled. Enable it in Pipeline Config first.",
                level="error",
            )
            return

        engine = PipelineEngine()
        published_count = 0
        failed_count = 0

        for draft in queryset.filter(status__in=["generated", "ready", "editing"]):
            slot, _ = engine.get_next_publish_slot()
            result = engine.publish_draft(draft, slot)
            if result:
                published_count += 1
            else:
                failed_count += 1

        if published_count > 0:
            self.message_user(
                request, f"Successfully published {published_count} article(s)."
            )
        if failed_count > 0:
            self.message_user(
                request,
                f"Failed to publish {failed_count} article(s).",
                level="warning",
            )

    publish_drafts.short_description = "Publish selected drafts to News"


@admin.register(PublishedArticle)
class PublishedArticleAdmin(admin.ModelAdmin):
    list_display = [
        "get_title",
        "source",
        "relevance_score",
        "publish_slot",
        "views_count",
        "published_at",
    ]
    list_filter = ["source", "published_at"]
    search_fields = ["news__title"]
    readonly_fields = ["published_at", "views_count", "engagement_score"]
    raw_id_fields = ["draft", "news"]
    date_hierarchy = "published_at"

    def get_title(self, obj):
        return obj.news.title[:50]

    get_title.short_description = "Title"


@admin.register(PipelineRun)
class PipelineRunAdmin(admin.ModelAdmin):
    list_display = [
        "batch_id",
        "run_type",
        "status",
        "source",
        "items_processed",
        "items_succeeded",
        "items_failed",
        "started_at",
        "duration_seconds",
    ]
    list_filter = ["run_type", "status", "source", "started_at"]
    search_fields = ["batch_id", "error_message"]
    readonly_fields = [
        "started_at",
        "completed_at",
        "duration_seconds",
        "logs",
    ]
    date_hierarchy = "started_at"


@admin.register(PipelineConfig)
class PipelineConfigAdmin(admin.ModelAdmin):
    list_display = ["key", "value", "updated_at", "updated_by"]
    search_fields = ["key", "description"]
    readonly_fields = ["updated_at"]


@admin.register(NewsUpvote)
class NewsUpvoteAdmin(admin.ModelAdmin):
    list_display = ["news", "user", "session_id", "created_at"]
    list_filter = ["created_at"]
    search_fields = ["news__title", "user__username", "session_id"]
    readonly_fields = ["created_at"]
    raw_id_fields = ["news", "user"]


# --- Learning Content Admin ---


class LearningContentAdmin(SummernoteModelAdmin):
    """Base admin for Guide, Lab, and Workshop models."""

    summernote_fields = ("content",)
    list_display = [
        "title",
        "difficulty",
        "category",
        "audience",
        "pricing",
        "is_published",
        "is_featured",
        "last_updated",
        "published_at",
    ]
    list_filter = [
        "is_published",
        "is_featured",
        "difficulty",
        "category",
        "audience",
        "pricing",
    ]
    search_fields = ["title", "short_description", "content"]
    prepopulated_fields = {"slug": ("title",)}
    filter_horizontal = ["tools_used"]
    readonly_fields = ["created_at", "updated_at"]
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "title",
                    "slug",
                    "short_description",
                    "content",
                    "featured_image",
                    "author",
                )
            },
        ),
        (
            "Classification",
            {
                "fields": (
                    "difficulty",
                    "estimated_time",
                    "category",
                    "audience",
                    "tools_used",
                )
            },
        ),
        (
            "Pricing",
            {
                "fields": ("pricing", "price_amount"),
                "classes": ("collapse",),
            },
        ),
        (
            "SEO",
            {
                "fields": ("meta_title", "meta_description"),
                "classes": ("collapse",),
            },
        ),
        (
            "Status & Dates",
            {
                "fields": (
                    "is_published",
                    "is_featured",
                    "last_updated",
                    "published_at",
                    "created_at",
                    "updated_at",
                )
            },
        ),
    )


@admin.register(Guide)
class GuideAdmin(SummernoteModelAdmin):
    """Full admin for Guide — extends LearningContentAdmin behaviour."""

    summernote_fields = ("content",)

    list_display = (
        "title",
        "author",
        "difficulty",
        "category",
        "audience",
        "pricing",
        "is_featured",
        "is_published",
        "published_at",
    )
    list_filter = (
        "difficulty",
        "category",
        "audience",
        "pricing",
        "is_featured",
        "is_published",
    )
    search_fields = ("title", "author", "short_description")
    prepopulated_fields = {"slug": ("title",)}
    filter_horizontal = ("tools_used",)
    readonly_fields = ("created_at", "updated_at")
    date_hierarchy = "published_at"
    ordering = ("-published_at",)

    fieldsets = (
        (
            "Content",
            {
                "fields": (
                    "title",
                    "slug",
                    "short_description",
                    "content",
                    "featured_image",
                    "author",
                )
            },
        ),
        (
            "Classification",
            {
                "fields": (
                    "difficulty",
                    "estimated_time",
                    "category",
                    "audience",
                    "tools_used",
                )
            },
        ),
        (
            "Pricing",
            {"fields": ("pricing", "price_amount")},
        ),
        (
            "SEO",
            {"fields": ("meta_title", "meta_description"), "classes": ("collapse",)},
        ),
        (
            "Publishing",
            {
                "fields": (
                    "is_published",
                    "is_featured",
                    "published_at",
                    "last_updated",
                    "created_at",
                    "updated_at",
                )
            },
        ),
    )


@admin.register(Lab)
class LabAdmin(SummernoteModelAdmin):
    """Full admin for Lab."""

    summernote_fields = ("content",)

    list_display = (
        "title",
        "author",
        "difficulty",
        "category",
        "audience",
        "pricing",
        "is_featured",
        "is_published",
        "published_at",
    )
    list_filter = (
        "difficulty",
        "category",
        "audience",
        "pricing",
        "is_featured",
        "is_published",
    )
    search_fields = ("title", "author", "short_description")
    prepopulated_fields = {"slug": ("title",)}
    filter_horizontal = ("tools_used",)
    readonly_fields = ("created_at", "updated_at")
    date_hierarchy = "published_at"
    ordering = ("-published_at",)

    fieldsets = (
        (
            "Content",
            {
                "fields": (
                    "title",
                    "slug",
                    "short_description",
                    "content",
                    "featured_image",
                    "author",
                )
            },
        ),
        (
            "Classification",
            {
                "fields": (
                    "difficulty",
                    "estimated_time",
                    "category",
                    "audience",
                    "tools_used",
                )
            },
        ),
        (
            "Pricing",
            {"fields": ("pricing", "price_amount")},
        ),
        (
            "SEO",
            {"fields": ("meta_title", "meta_description"), "classes": ("collapse",)},
        ),
        (
            "Publishing",
            {
                "fields": (
                    "is_published",
                    "is_featured",
                    "published_at",
                    "last_updated",
                    "created_at",
                    "updated_at",
                )
            },
        ),
    )


@admin.register(Workshop)
class WorkshopAdmin(SummernoteModelAdmin):
    """Full admin for Workshop."""

    summernote_fields = ("content",)

    list_display = (
        "title",
        "author",
        "difficulty",
        "category",
        "audience",
        "pricing",
        "is_featured",
        "is_published",
        "published_at",
    )
    list_filter = (
        "difficulty",
        "category",
        "audience",
        "pricing",
        "is_featured",
        "is_published",
    )
    search_fields = ("title", "author", "short_description")
    prepopulated_fields = {"slug": ("title",)}
    filter_horizontal = ("tools_used",)
    readonly_fields = ("created_at", "updated_at")
    date_hierarchy = "published_at"
    ordering = ("-published_at",)

    fieldsets = (
        (
            "Content",
            {
                "fields": (
                    "title",
                    "slug",
                    "short_description",
                    "content",
                    "featured_image",
                    "author",
                )
            },
        ),
        (
            "Classification",
            {
                "fields": (
                    "difficulty",
                    "estimated_time",
                    "category",
                    "audience",
                    "tools_used",
                )
            },
        ),
        (
            "Pricing",
            {"fields": ("pricing", "price_amount")},
        ),
        (
            "SEO",
            {"fields": ("meta_title", "meta_description"), "classes": ("collapse",)},
        ),
        (
            "Publishing",
            {
                "fields": (
                    "is_published",
                    "is_featured",
                    "published_at",
                    "last_updated",
                    "created_at",
                    "updated_at",
                )
            },
        ),
    )


@admin.register(FintechCheck)
class FintechCheckAdmin(admin.ModelAdmin):
    list_display = ["name", "slug", "sort_order"]
    prepopulated_fields = {"slug": ("name",)}
    ordering = ["sort_order"]


@admin.register(FintechRating)
class FintechRatingAdmin(admin.ModelAdmin):
    list_display = ["tool", "criterion", "stack", "result", "reviewed_at"]
    list_filter = ["stack", "result", "criterion"]
    search_fields = ["tool__name", "rationale", "evidence_url"]
    raw_id_fields = ["tool", "criterion"]


@admin.register(FintechEvidencePage)
class FintechEvidencePageAdmin(admin.ModelAdmin):
    list_display = ["tool", "title", "url", "crawled_at"]
    search_fields = ["tool__name", "url", "title"]
    raw_id_fields = ["tool"]
    readonly_fields = ["crawled_at"]


@admin.register(ServiceInquiry)
class ServiceInquiryAdmin(admin.ModelAdmin):
    list_display = ["offer", "contact_name", "contact_email", "status", "created_at"]
    list_filter = ["offer", "status", "created_at"]
    search_fields = ["contact_email", "contact_name", "company", "workflow"]
    readonly_fields = ["created_at"]


@admin.register(CatalogEvent)
class CatalogEventAdmin(admin.ModelAdmin):
    list_display = [
        "event_name",
        "entity_type",
        "entity_slug",
        "surface",
        "counts_for_ranking",
        "created_at",
    ]
    list_filter = ["event_name", "counts_for_ranking", "entity_type"]
    search_fields = ["entity_slug", "event_id", "session_id"]
    readonly_fields = ["created_at", "event_id", "context"]
