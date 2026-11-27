"""Read-only admin view of ingested documents and their chunks."""

from django.contrib import admin

from apps.knowledge.models import Chunk, Document


class ChunkInline(admin.TabularInline):
    model = Chunk
    fields = ("heading", "ordinal")
    readonly_fields = ("heading", "ordinal")
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("title", "slug", "category", "updated_at")
    search_fields = ("title", "slug")
    list_filter = ("category",)
    readonly_fields = ("checksum", "updated_at")
    inlines = (ChunkInline,)
