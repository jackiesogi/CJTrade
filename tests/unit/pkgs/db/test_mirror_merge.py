"""Merging broker mirror databases into the one shared per broker.

CJShell used to write ``<broker>_<username>.db`` while scripts and arenaxd
wrote ``<broker>.db``, so an order placed from one could not be cancelled
from the other. These check the merge that brings the old files together.
"""
import pytest
from cjtrade.pkgs import paths
from cjtrade.pkgs.db.db_api import connect_sqlite
from cjtrade.pkgs.db.db_api import get_bkr_order_id_from_db
from cjtrade.pkgs.db.db_api import get_cj_order_id_from_db
from cjtrade.pkgs.db.db_api import insert_new_ordermap_item_to_db
from cjtrade.pkgs.db.db_api import merge_legacy_mirrors
from cjtrade.pkgs.db.db_api import merge_mirror_db
from cjtrade.pkgs.db.db_api import prepare_cjtrade_tables


def mirror(path, maps=()):
    conn = connect_sqlite(str(path))
    prepare_cjtrade_tables(conn)
    for cj, sj in maps:
        insert_new_ordermap_item_to_db(conn=conn, cj_order_id=cj, bkr_order_id=sj, broker="sinopac")
    return conn


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CJTRADE_HOME", str(tmp_path))
    (paths.data_dir() / "mirrors").mkdir(parents=True, exist_ok=True)
    return tmp_path


class TestMergeMirrorDb:
    def test_the_order_map_of_the_other_file_is_copied(self, tmp_path):
        mirror(tmp_path / "old.db", [("cj1", "sj1"), ("cj2", "sj2")]).close()
        shared = mirror(tmp_path / "shared.db")
        assert merge_mirror_db(shared, str(tmp_path / "old.db")) == 2
        assert get_bkr_order_id_from_db(shared, "cj1") == "sj1"
        assert get_cj_order_id_from_db(shared, "sj2") == "cj2"

    def test_merging_again_adds_nothing(self, tmp_path):
        mirror(tmp_path / "old.db", [("cj1", "sj1")]).close()
        shared = mirror(tmp_path / "shared.db")
        merge_mirror_db(shared, str(tmp_path / "old.db"))
        assert merge_mirror_db(shared, str(tmp_path / "old.db")) == 0
        assert shared.execute("SELECT count(*) FROM CJ_OrderMap")[0][0] == 1

    def test_a_row_the_shared_file_already_has_is_kept(self, tmp_path):
        mirror(tmp_path / "old.db", [("cj1", "stale")]).close()
        shared = mirror(tmp_path / "shared.db", [("cj1", "sj1")])
        merge_mirror_db(shared, str(tmp_path / "old.db"))
        assert get_bkr_order_id_from_db(shared, "cj1") == "sj1"

    def test_the_other_file_is_not_changed(self, tmp_path):
        mirror(tmp_path / "old.db", [("cj1", "sj1")]).close()
        shared = mirror(tmp_path / "shared.db", [("cj2", "sj2")])
        merge_mirror_db(shared, str(tmp_path / "old.db"))
        old = connect_sqlite(str(tmp_path / "old.db"))
        assert old.execute("SELECT cj_order_id FROM CJ_OrderMap") == [("cj1",)]

    def test_a_file_without_the_tables_merges_nothing(self, tmp_path):
        connect_sqlite(str(tmp_path / "empty.db")).close()
        shared = mirror(tmp_path / "shared.db")
        assert merge_mirror_db(shared, str(tmp_path / "empty.db")) == 0


class TestMergeLegacyMirrors:
    def test_the_old_cjshell_file_of_this_user_is_merged(self, home):
        mirror(paths.mirror_db_path("sinopac", "user000"), [("cj1", "sj1")]).close()
        shared = mirror(paths.mirror_db_path("sinopac"))
        assert merge_legacy_mirrors(shared, "sinopac", "user000") is True
        assert get_bkr_order_id_from_db(shared, "cj1") == "sj1"

    def test_another_users_or_a_deliberately_separate_file_is_left_alone(self, home):
        """A mirror kept separate on purpose, under its own name, used to be
        pulled in just for matching <broker>_*.db."""
        mirror(paths.mirror_db_path("sinopac", "test"), [("cj2", "sj2")]).close()
        mirror(paths.mirror_db_path("fubon", "user000"), [("cj3", "sj3")]).close()
        shared = mirror(paths.mirror_db_path("sinopac"))
        assert merge_legacy_mirrors(shared, "sinopac", "user000") is True
        assert get_bkr_order_id_from_db(shared, "cj2") is None
        assert get_bkr_order_id_from_db(shared, "cj3") is None

    def test_a_file_is_merged_once_and_later_writes_to_it_are_not(self, home):
        old_path = paths.mirror_db_path("sinopac", "user000")
        mirror(old_path, [("cj1", "sj1")]).close()
        shared = mirror(paths.mirror_db_path("sinopac"))
        merge_legacy_mirrors(shared, "sinopac", "user000")
        later = connect_sqlite(str(old_path))
        insert_new_ordermap_item_to_db(conn=later, cj_order_id="cj_late",
                                       bkr_order_id="sj_late", broker="sinopac")
        later.close()
        assert merge_legacy_mirrors(shared, "sinopac", "user000") is True
        assert get_bkr_order_id_from_db(shared, "cj_late") is None

    def test_a_failed_copy_changes_nothing_and_is_tried_again(self, home, monkeypatch):
        from cjtrade.pkgs.db import db_api
        mirror(paths.mirror_db_path("sinopac", "user000"), [("cj1", "sj1")]).close()
        shared = mirror(paths.mirror_db_path("sinopac"))
        real = db_api._MIRROR_TABLES
        # "nope" exists in the old file but not in the shared one, so copying
        # it fails after CJ_OrderMap's rows are already in.
        extra = connect_sqlite(str(paths.mirror_db_path("sinopac", "user000")))
        extra.execute("CREATE TABLE nope (x INTEGER)")
        extra.commit()
        extra.close()
        monkeypatch.setattr(db_api, "_MIRROR_TABLES", ("CJ_OrderMap", "nope"))
        assert merge_legacy_mirrors(shared, "sinopac", "user000") is False
        assert get_bkr_order_id_from_db(shared, "cj1") is None     # rolled back
        monkeypatch.setattr(db_api, "_MIRROR_TABLES", real)
        assert merge_legacy_mirrors(shared, "sinopac", "user000") is True
        assert get_bkr_order_id_from_db(shared, "cj1") == "sj1"

    def test_no_old_file_is_nothing_to_do(self, home):
        shared = mirror(paths.mirror_db_path("sinopac"))
        assert merge_legacy_mirrors(shared, "sinopac", "user000") is True
