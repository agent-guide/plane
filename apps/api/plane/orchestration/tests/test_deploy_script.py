# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
from pathlib import Path

from django.test import SimpleTestCase


class AliyunDeploymentSafetyTests(SimpleTestCase):
    def test_maintenance_migration_recovery_and_dag_republish_order(self):
        script = (Path(__file__).parents[5] / "scripts" / "deploy-aliyun.sh").read_text()
        pause = script.index("systemctl --user stop plane-api airflow-scheduler plane-worker plane-celery-worker")
        backup = script.index("pg_dump -U plane -Fc plane")
        migrate = script.index("python manage.py migrate")
        republish = script.index("python manage.py republish_orchestration_dags")
        router = script.index("python manage.py provision_workflow_router --all-bound")
        deployed = script.index('printf \'%s\\n\' "$COMMIT" > "$REPO_DIR/DEPLOYED"')
        assert pause < backup < migrate < router < republish < deployed
        assert "trap resume_after_failed_deploy EXIT" in script
        assert script.index("MAINTENANCE_ACTIVE=1") < pause
        assert 'MAINTENANCE_ACTIVE=0' in script
        assert 'flock -n 9' in script
        assert 'pg_restore --list' in script
        assert 'python manage.py migrate --check' in script
        assert 'airflow dags list-import-errors' in script
        assert "grep -xc 'plane-worker'" in script
        assert 'flock -u 9' in script
        assert 'list-import-errors --output json' in script
        assert '禁止启动旧代码' in script
        assert '恢复失败:' in script
        assert 'grep -v ":$ROLLBACK_TAG$"' in script
        assert 'DEPLOYED.previous' in script
        assert '保留全部现存版本镜像，不自动清理' in script
        assert 'logger -t plane-deploy' in script
