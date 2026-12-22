
from django.contrib import admin

from .models import AIState, Decision, StateTransition,EngineEvent


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AIState)
class AIStateAdmin(ReadOnly):
    list_display = ("state", "detail", "since")


@admin.register(StateTransition)
class StateTransitionAdmin(ReadOnly):
    list_display = ("created_at", "from_state", "to_state", "reason")


@admin.register(Decision)
class DecisionAdmin(ReadOnly):
    list_display = ("created_at", "timeframe", "action", "strategy", "score", "edge_validated")
    list_filter = ("action", "timeframe", "strategy")

@admin.register(EngineEvent)
class EngineEventAdmin(ReadOnly): list_display = ("created_at", "engine", "ok", "detail")