# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Asset URLs are served inline only for allow-listed image types, with the response
Content-Type pinned to that type. Any other type, or a missing type, is served as an
attachment with no Content-Type override."""

from unittest import mock

import pytest
from rest_framework.test import APIClient

from plane.db.models import DeployBoard, FileAsset, Project
from plane.tests.factories import ProjectFactory, ProjectMemberFactory


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize(
    "claimed_type, expected_disposition, expected_type",
    [
        ("image/png", "inline", "image/png"),
        ("text/plain", "inline", "text/plain; charset=utf-8"),
        ("application/pdf", "inline", "application/pdf"),
        ("image/svg+xml", "attachment", None),
        ("text/html", "attachment", None),
        (None, "attachment", None),
    ],
)
def test_static_asset_disposition_follows_allow_list(
    workspace, create_user, claimed_type, expected_disposition, expected_type
):
    attributes = {"name": "a.png", "size": 10}
    if claimed_type:
        attributes["type"] = claimed_type
    asset = FileAsset.objects.create(
        attributes=attributes,
        asset=f"{workspace.id}/avatar",
        size=10,
        workspace=workspace,
        user=create_user,
        created_by=create_user,
        entity_type=FileAsset.EntityTypeContext.USER_AVATAR,
        is_uploaded=True,
    )

    with mock.patch("plane.settings.storage.boto3") as mock_boto3:
        s3_client = mock_boto3.client.return_value
        s3_client.generate_presigned_url.return_value = "https://signed.example/avatar"
        response = APIClient().get(f"/api/assets/v2/static/{asset.id}/")

    assert response.status_code == 302
    params = s3_client.generate_presigned_url.call_args.kwargs["Params"]
    assert params["ResponseContentDisposition"].split(";")[0] == expected_disposition
    assert params.get("ResponseContentType") == expected_type
    assert "a.png" in params["ResponseContentDisposition"]


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize(
    "claimed_type, expected_disposition, expected_type",
    [
        ("image/png", "inline", "image/png"),
        ("image/svg+xml", "attachment", None),
    ],
)
def test_spaces_asset_disposition_follows_allow_list(
    workspace, create_user, claimed_type, expected_disposition, expected_type
):
    project = Project.objects.create(name="Board Project", identifier="BRD", workspace=workspace)
    deploy_board = DeployBoard.objects.create(
        entity_name="project", entity_identifier=project.id, project=project, workspace=workspace
    )
    asset = FileAsset.objects.create(
        attributes={"name": "a.png", "type": claimed_type, "size": 10},
        asset=f"{workspace.id}/description",
        size=10,
        workspace=workspace,
        project=project,
        created_by=create_user,
        entity_type=FileAsset.EntityTypeContext.ISSUE_DESCRIPTION,
        is_uploaded=True,
    )

    with mock.patch("plane.settings.storage.boto3") as mock_boto3:
        s3_client = mock_boto3.client.return_value
        s3_client.generate_presigned_url.return_value = "https://signed.example/description"
        response = APIClient().get(f"/api/public/assets/v2/anchor/{deploy_board.anchor}/{asset.id}/")

    assert response.status_code == 302
    params = s3_client.generate_presigned_url.call_args.kwargs["Params"]
    assert params["ResponseContentDisposition"].split(";")[0] == expected_disposition
    assert params.get("ResponseContentType") == expected_type
    assert "a.png" in params["ResponseContentDisposition"]


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize(
    "attributes, expected_disposition",
    [
        ({"name": 123, "type": "image/png", "size": 10}, "inline"),
        ({"name": "a.png", "type": 123, "size": 10}, "attachment"),
    ],
)
def test_static_asset_with_non_string_attributes_still_redirects(
    workspace, create_user, attributes, expected_disposition
):
    asset = FileAsset.objects.create(
        attributes=attributes,
        asset=f"{workspace.id}/avatar",
        size=10,
        workspace=workspace,
        user=create_user,
        created_by=create_user,
        entity_type=FileAsset.EntityTypeContext.USER_AVATAR,
        is_uploaded=True,
    )

    with mock.patch("plane.settings.storage.boto3") as mock_boto3:
        s3_client = mock_boto3.client.return_value
        s3_client.generate_presigned_url.return_value = "https://signed.example/avatar"
        response = APIClient().get(f"/api/assets/v2/static/{asset.id}/")

    assert response.status_code == 302
    params = s3_client.generate_presigned_url.call_args.kwargs["Params"]
    assert params["ResponseContentDisposition"].startswith(f"{expected_disposition}; filename*=UTF-8''")


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize(
    "route_kind, query, claimed_type, expected_disposition, expected_type",
    [
        ("project", "?disposition=inline", "text/plain", "inline", "text/plain; charset=utf-8"),
        ("workspace", "?disposition=inline", "text/plain", "inline", "text/plain; charset=utf-8"),
        ("project", "?disposition=inline", "image/svg+xml", "attachment", None),
        ("project", "", "text/plain", "attachment", None),
    ],
)
def test_entity_asset_urls_follow_inline_allow_list(
    workspace, create_user, route_kind, query, claimed_type, expected_disposition, expected_type
):
    """The actual FileAsset.asset_url routes, not only the /download/ aliases."""
    project = ProjectFactory(workspace=workspace, identifier="FA")
    ProjectMemberFactory(project=project, member=create_user, role=20)
    asset = FileAsset.objects.create(
        attributes={"name": "comment.txt", "type": claimed_type, "size": 10},
        asset=f"{workspace.id}/comment",
        size=10,
        workspace=workspace,
        project=project,
        created_by=create_user,
        entity_type=FileAsset.EntityTypeContext.COMMENT_DESCRIPTION,
        is_uploaded=True,
    )
    client = APIClient()
    client.force_authenticate(create_user)
    base = f"/api/assets/v2/workspaces/{workspace.slug}"
    url = (f"{base}/projects/{project.id}/{asset.id}/" if route_kind == "project" else f"{base}/{asset.id}/") + query

    with mock.patch("plane.settings.storage.boto3") as mock_boto3:
        s3_client = mock_boto3.client.return_value
        s3_client.generate_presigned_url.return_value = "https://signed.example/comment"
        response = client.get(url)

    assert response.status_code == 302
    params = s3_client.generate_presigned_url.call_args.kwargs["Params"]
    assert params["ResponseContentDisposition"].split(";")[0] == expected_disposition
    assert params.get("ResponseContentType") == expected_type
