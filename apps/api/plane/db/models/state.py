# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Django imports
from django.db import models
from django.template.defaultfilters import slugify
from django.db.models import Q

# Module imports
from .project import ProjectBaseModel
from plane.db.mixins import SoftDeletionManager

class StateGroup(models.TextChoices):
    BACKLOG = "backlog", "Backlog"
    UNSTARTED = "unstarted", "Unstarted"
    STARTED = "started", "Started"
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"
    TRIAGE = "triage", "Triage"


# Default states（英文规范词表——状态名是项目数据、多语言通用基线，两端显示
# 都跟着它走；用户可改名成任何语言，不影响 runtime 寻址，见 external_id
# 标签说明）. States tagged with
# external_source="experts-runtime" carry external_id = the Runtime control
# status (queued/running/waiting_human/blocked/failed/completed/cancelled):
# the runtime's outbound projection addresses the target state by this tag.
# Todo (unstarted) stays untagged for manual human flow; the runtime never
# writes it.
# 色板与前端 packages/constants STATE_GROUPS 同源（2026-11-30 新色板：backlog
# 锌灰 / unstarted 靛 / started 琥珀 / completed 绿 / cancelled 红；Waiting=深琥珀、
# Blocked=灰蓝为组内中间色保持列间区分）。两处默认值必须一致——守护测试
# test_default_state_palette 把关；看板列头读 DB 行级 state.color，constants
# 只驱动组级回退图标，任一侧漂移即新旧项目不一致。
DEFAULT_STATES = [
    {
        "name": "Backlog",
        "color": "#6F6F76",
        "sequence": 15000,
        "group": StateGroup.BACKLOG.value,
        "default": True,
        "external_id": "queued",
    },
    {
        "name": "Todo",
        "color": "#636B9E",
        "sequence": 25000,
        "group": StateGroup.UNSTARTED.value,
    },
    {
        "name": "In Progress",
        "color": "#A3803A",
        "sequence": 35000,
        "group": StateGroup.STARTED.value,
        "external_id": "running",
    },
    {
        "name": "Waiting Confirmation",
        "color": "#3D7E8E",
        "sequence": 38000,
        "group": StateGroup.STARTED.value,
        "external_id": "waiting_human",
    },
    {
        "name": "Blocked",
        "color": "#9D6390",
        "sequence": 41000,
        "group": StateGroup.STARTED.value,
        "external_id": "blocked",
    },
    {
        "name": "Done",
        "color": "#4C8A63",
        "sequence": 45000,
        "group": StateGroup.COMPLETED.value,
        "external_id": "completed",
    },
    {
        "name": "Failed",
        "color": "#AB4F48",
        "sequence": 52000,
        "group": StateGroup.CANCELLED.value,
        "external_id": "failed",
    },
    {
        "name": "Cancelled",
        "color": "#6F6F76",
        "sequence": 55000,
        "group": StateGroup.CANCELLED.value,
        "external_id": "cancelled",
    },
    {
        "name": "Triage",
        "color": "#3F3F46",
        "sequence": 65000,
        "group": StateGroup.TRIAGE.value,
    },
]

EXTERNAL_STATE_SOURCE = "experts-runtime"

# 承载编排域执行状态落点的标签全集：按 external_id 寻址的投影只认这些值，
# 带这些标签的状态属于流程职责，不能被普通编辑/删除绕过。
RUNTIME_STATE_ROLES = frozenset(
    {"queued", "running", "waiting_human", "blocked", "completed", "failed", "cancelled"}
)

# 旧默认色（2026-11-30 新色板之前）：按 (group, color) 精确识别未被动过的
# 存量状态行——回填命令 align_state_palette 只改这些，用户自定义色不碰。
LEGACY_DEFAULT_STATE_COLORS = {
    (StateGroup.BACKLOG.value, "#60646C"): "#6F6F76",
    (StateGroup.UNSTARTED.value, "#60646C"): "#636B9E",
    (StateGroup.STARTED.value, "#F59E0B"): "#A3803A",
    (StateGroup.STARTED.value, "#A16207"): "#8A6D3B",
    (StateGroup.STARTED.value, "#9AA4BC"): "#7D8598",
    (StateGroup.COMPLETED.value, "#46A758"): "#4C8A63",
    (StateGroup.CANCELLED.value, "#DC2626"): "#AB4F48",
    (StateGroup.CANCELLED.value, "#9AA4BC"): "#AB4F48",
    (StateGroup.TRIAGE.value, "#4E5355"): "#3F3F46",
    # 12-06 过渡版（当日二版前的中间色，重跑命令即可对齐最终版）
    (StateGroup.STARTED.value, "#8A6D3B"): "#3D7E8E",
    (StateGroup.STARTED.value, "#7D8598"): "#9D6390",
    (StateGroup.CANCELLED.value, "#AB4F48"): "#6F6F76",
}


class StateManager(SoftDeletionManager):
    """Default manager - excludes triage states"""

    def get_queryset(self):
        return super().get_queryset().exclude(group=StateGroup.TRIAGE.value)


class TriageStateManager(SoftDeletionManager):
    """Manager for triage states only"""

    def get_queryset(self):
        return super().get_queryset().filter(group=StateGroup.TRIAGE.value)


class State(ProjectBaseModel):
    name = models.CharField(max_length=255, verbose_name="State Name")
    description = models.TextField(verbose_name="State Description", blank=True)
    color = models.CharField(max_length=255, verbose_name="State Color")
    slug = models.SlugField(max_length=100, blank=True)
    sequence = models.FloatField(default=65535)
    group = models.CharField(
        choices=StateGroup.choices,
        default=StateGroup.BACKLOG,
        max_length=20,
    )
    is_triage = models.BooleanField(default=False)
    default = models.BooleanField(default=False)
    external_source = models.CharField(max_length=255, null=True, blank=True)
    external_id = models.CharField(max_length=255, blank=True, null=True)
    # Archival is independent from soft deletion: archived definitions remain
    # addressable by historical Issues and board columns, but cannot be selected
    # for new work or new workflow versions.
    archived_at = models.DateTimeField(null=True, blank=True)

    objects = StateManager()
    all_state_objects = models.Manager()
    triage_objects = TriageStateManager()

    def __str__(self):
        """Return name of the state"""
        return f"{self.name} <{self.project.name}>"

    @property
    def is_archived(self):
        return self.archived_at is not None

    class Meta:
        unique_together = ["name", "project", "deleted_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["name", "project"],
                condition=Q(deleted_at__isnull=True),
                name="state_unique_name_project_when_deleted_at_null",
            ),
            # 编排域寻址标签唯一（同项目同标签只允许一态，防脏数据导致打标随机命中）
            models.UniqueConstraint(
                fields=["project", "external_id"],
                condition=Q(deleted_at__isnull=True) & Q(archived_at__isnull=True) & ~Q(external_id="") & Q(external_id__isnull=False),
                name="state_unique_external_id_per_project",
            ),
        ]
        verbose_name = "State"
        verbose_name_plural = "States"
        db_table = "states"
        ordering = ("sequence",)

    def save(self, *args, **kwargs):
        self.slug = slugify(self.name)
        if self._state.adding:
            # Get the maximum sequence value from the database
            last_id = State.objects.filter(project=self.project).aggregate(largest=models.Max("sequence"))["largest"]
            # if last_id is not None
            if last_id is not None:
                self.sequence = last_id + 15000

        return super().save(*args, **kwargs)


class StateIssueMigration(ProjectBaseModel):
    """Recoverable, explicit batch migration of Issue.state references.

    The batch stores the exact selected Issue IDs. Rollback only restores cards
    that still point at target_state; later user/runtime changes are never
    overwritten.
    """

    source_state = models.ForeignKey(State, on_delete=models.PROTECT, related_name="outgoing_issue_migrations")
    target_state = models.ForeignKey(State, on_delete=models.PROTECT, related_name="incoming_issue_migrations")
    issue_ids = models.JSONField(default=list)
    reverted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "state_issue_migrations"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["project", "source_state", "created_at"])]
