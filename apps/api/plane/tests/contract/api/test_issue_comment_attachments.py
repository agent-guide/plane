# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only

import pytest

from plane.app.serializers.issue import IssueCommentSerializer
from plane.db.models import FileAsset, Issue, IssueComment, Project


@pytest.mark.contract
@pytest.mark.django_db
def test_comment_attachment_details_exclude_deleted_and_unfinished(workspace, create_user):
    project = Project.objects.create(name="P", identifier="P", workspace=workspace, created_by=create_user)
    issue = Issue.objects.create(name="I", workspace=workspace, project=project, created_by=create_user)
    comment = IssueComment.objects.create(
        issue=issue, project=project, workspace=workspace, actor=create_user,
        created_by=create_user, comment_html="<p>supplement</p>",
    )
    assets = []
    for name, uploaded, deleted in (("visible.txt", True, False), ("deleted.txt", True, True), ("pending.txt", False, False)):
        assets.append(FileAsset.objects.create(
            workspace=workspace, project=project, comment=comment, created_by=create_user,
            entity_type=FileAsset.EntityTypeContext.COMMENT_DESCRIPTION,
            attributes={"name": name, "size": 1, "type": "text/plain"},
            asset=f"{workspace.id}/{name}", size=1, is_uploaded=uploaded, is_deleted=deleted,
        ))
    details = IssueCommentSerializer(comment).data["attachment_details"]
    assert [item["attributes"]["name"] for item in details] == ["visible.txt"]
    comment.visible_assets = [assets[0]]
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    with CaptureQueriesContext(connection) as queries:
        assert str(IssueCommentSerializer(comment).get_attachment_details(comment)[0]["id"]) == str(assets[0].id)
    assert len(queries) == 0
