"""
Tests for the backup-without-original debug message format in utils/tracking.py.

The format_backup_without_original helper is extracted to make this logic
testable without starting an HTTP server.
"""
import os
import sys
import pytest
from unittest.mock import MagicMock, patch


@pytest.fixture(scope="module")
def tracking_module():
    """Import utils/tracking.py with its dependencies stubbed, and no initial run."""
    stubs = {name: MagicMock() for name in ("classes.host", "classes.volume", "classes.repository", "schedule_tracker", "utils.config")}
    sys.modules.pop("utils.tracking", None)
    with patch.dict("sys.modules", stubs), patch("threading.Thread"):
        import utils.tracking
        yield utils.tracking
    sys.modules.pop("utils.tracking", None)


class TestFormatBackupWithoutOriginal:
    """Tests for the format_backup_without_original helper."""

    def test_single_storage_host(self, tracking_module):
        """When only one host holds copies, it appears after 'copies on:'."""
        backups = [
            {"type": "volume", "source_host": "avalon", "name": "lucos_contacts_staticfiles", "stored_host": "aurora"},
        ]
        result = tracking_module.format_backup_without_original(
            "avalon/lucos_contacts_staticfiles", backups
        )
        assert result == "avalon/lucos_contacts_staticfiles (copies on: aurora)"

    def test_multiple_storage_hosts_sorted(self, tracking_module):
        """Multiple storage hosts appear sorted alphabetically."""
        backups = [
            {"type": "volume", "source_host": "avalon", "name": "lucos_photos_postgres_data", "stored_host": "xwing"},
            {"type": "volume", "source_host": "avalon", "name": "lucos_photos_postgres_data", "stored_host": "aurora"},
            {"type": "volume", "source_host": "avalon", "name": "lucos_photos_postgres_data", "stored_host": "salvare"},
            {"type": "volume", "source_host": "avalon", "name": "lucos_photos_postgres_data", "stored_host": "avalon"},
        ]
        result = tracking_module.format_backup_without_original(
            "avalon/lucos_photos_postgres_data", backups
        )
        assert result == "avalon/lucos_photos_postgres_data (copies on: aurora, avalon, salvare, xwing)"

    def test_repository_backups_not_counted(self, tracking_module):
        """Repository backups with the same name must not be counted (volume and one-off copies are)."""
        backups = [
            {"type": "volume", "source_host": "avalon", "name": "lucos_notes_stateFile", "stored_host": "salvare"},
            {"type": "repository", "source_host": "avalon", "name": "lucos_notes_stateFile", "stored_host": "aurora"},
            {"type": "one-off", "source_host": "avalon", "name": "lucos_notes_stateFile", "stored_host": "xwing"},
        ]
        result = tracking_module.format_backup_without_original(
            "avalon/lucos_notes_stateFile", backups
        )
        # 'salvare' (volume) and 'xwing' (one-off), but not the repository on 'aurora'
        assert result == "avalon/lucos_notes_stateFile (copies on: salvare, xwing)"

    def test_deduplicates_storage_hosts(self, tracking_module):
        """Multiple backup instances from the same storage host count once."""
        backups = [
            {"type": "volume", "source_host": "avalon", "name": "lucos_photos_postgres_data", "stored_host": "aurora"},
            {"type": "volume", "source_host": "avalon", "name": "lucos_photos_postgres_data", "stored_host": "aurora"},
        ]
        result = tracking_module.format_backup_without_original(
            "avalon/lucos_photos_postgres_data", backups
        )
        assert result == "avalon/lucos_photos_postgres_data (copies on: aurora)"

    def test_unrelated_backup_not_included(self, tracking_module):
        """Backups for a different volume name must not pollute the result."""
        backups = [
            {"type": "volume", "source_host": "avalon", "name": "lucos_photos_postgres_data", "stored_host": "aurora"},
            {"type": "volume", "source_host": "avalon", "name": "lucos_contacts_db_data", "stored_host": "salvare"},
        ]
        result = tracking_module.format_backup_without_original(
            "avalon/lucos_photos_postgres_data", backups
        )
        assert "salvare" not in result
        assert result == "avalon/lucos_photos_postgres_data (copies on: aurora)"

    def test_different_source_host_not_included(self, tracking_module):
        """Backup copies for the same volume name but different source host must not be included."""
        backups = [
            {"type": "volume", "source_host": "salvare", "name": "lucos_photos_postgres_data", "stored_host": "aurora"},
        ]
        result = tracking_module.format_backup_without_original(
            "avalon/lucos_photos_postgres_data", backups
        )
        # salvare's copy is not for avalon's volume
        assert "aurora" not in result
        assert result == "avalon/lucos_photos_postgres_data (copies on: )"
