from datetime import date

import pytest

from inventory.db import Database
from inventory.models import AssetIn
from inventory.service import Conflict, InvalidImport, Inventory, NotFound

TODAY = date(2026, 6, 1)


@pytest.fixture
def inv(tmp_path):
    return Inventory(Database(str(tmp_path / "inv.db")), today=lambda: TODAY)


def laptop(tag="LT-00001", serial="C02SERIAL01", **extra) -> AssetIn:
    return AssetIn(asset_tag=tag, serial=serial, model="MacBook Pro 14", category="laptop", **extra)


def test_new_assets_start_in_stock(inv):
    asset = inv.create(laptop(), "it@example.com")
    assert (asset.status, asset.assigned_to) == ("in_stock", None)
    assert [h.action for h in inv.history("LT-00001")] == ["created"]


def test_tags_and_serials_are_unique(inv):
    inv.create(laptop(), "it")
    with pytest.raises(Conflict):
        inv.create(laptop(serial="OTHER0001"), "it")
    with pytest.raises(Conflict):
        inv.create(laptop(tag="LT-00002"), "it")


def test_assign_and_return_lifecycle_with_history(inv):
    inv.create(laptop(), "it")
    assigned = inv.assign("LT-00001", "Dana@Example.com", "it", "new hire")
    assert (assigned.status, assigned.assigned_to) == ("assigned", "dana@example.com")

    returned = inv.return_asset("LT-00001", "it", "damaged", "cracked screen")
    assert (returned.status, returned.assigned_to) == ("repair", None)

    history = inv.history("LT-00001")
    assert [h.action for h in history] == ["created", "assigned", "returned"]
    assert history[2].detail == "from dana@example.com, condition damaged cracked screen"


@pytest.mark.parametrize("status", ["repair", "retired"])
def test_only_in_stock_assets_can_be_assigned(inv, status):
    inv.create(laptop(), "it")
    inv.set_status("LT-00001", status, "it")
    with pytest.raises(Conflict, match="only in-stock"):
        inv.assign("LT-00001", "dana@example.com", "it")


def test_assigned_asset_must_be_returned_before_retiring(inv):
    inv.create(laptop(), "it")
    inv.assign("LT-00001", "dana@example.com", "it")
    with pytest.raises(Conflict, match="Cannot change"):
        inv.set_status("LT-00001", "retired", "it")
    with pytest.raises(Conflict, match="only in-stock"):
        inv.assign("LT-00001", "omer@example.com", "it")


def test_retired_is_final(inv):
    inv.create(laptop(), "it")
    inv.set_status("LT-00001", "retired", "it")
    with pytest.raises(Conflict):
        inv.set_status("LT-00001", "in_stock", "it")


def test_returning_an_unassigned_asset_fails(inv):
    inv.create(laptop(), "it")
    with pytest.raises(Conflict, match="not assigned"):
        inv.return_asset("LT-00001", "it")


def test_unknown_tag(inv):
    with pytest.raises(NotFound):
        inv.get("LT-99999")
    with pytest.raises(NotFound):
        inv.history("LT-99999")


def test_search_by_status_text_and_person(inv):
    inv.create(laptop(), "it")
    inv.create(laptop("LT-00002", "C02SERIAL02"), "it")
    inv.assign("LT-00002", "dana@example.com", "it")
    assert [a.asset_tag for a in inv.search(status="assigned")] == ["LT-00002"]
    assert [a.asset_tag for a in inv.search(q="SERIAL01")] == ["LT-00001"]
    assert [a.asset_tag for a in inv.search(assigned_to="DANA@example.com")] == ["LT-00002"]


def test_summary_warns_about_warranties_ending_soon(inv):
    inv.create(laptop(warranty_end=date(2026, 7, 1)), "it")  # in 30 days
    inv.create(laptop("LT-00002", "C02SERIAL02", warranty_end=date(2027, 1, 1)), "it")
    inv.create(laptop("LT-00003", "C02SERIAL03", warranty_end=date(2026, 6, 15)), "it")
    inv.set_status("LT-00003", "retired", "it")  # retired assets don't need a warning
    summary = inv.summary()
    assert summary["total"] == 3
    assert summary["by_status"] == {"in_stock": 2, "retired": 1}
    assert [w["asset_tag"] for w in summary["warranty_ending_soon"]] == ["LT-00001"]


def test_warranty_must_end_after_purchase():
    with pytest.raises(ValueError):
        laptop(purchase_date=date(2026, 1, 1), warranty_end=date(2025, 1, 1))


def test_csv_import_is_all_or_nothing(inv):
    good = (
        "asset_tag,serial,model,category\nLT-00010,SERIAL0010,Air,laptop\nMN-00011,SERIAL0011,Dell,monitor\n"
    )
    assert inv.import_csv(good, "it") == 2

    bad = (
        "asset_tag,serial,model,category\n"
        "LT-00020,SERIAL0020,Air,laptop\n"
        "bad tag,SERIAL0021,Air,laptop\n"
        "LT-00022,SERIAL0022,Air,toaster\n"
    )
    with pytest.raises(InvalidImport) as err:
        inv.import_csv(bad, "it")
    assert err.value.errors == ["line 3: invalid asset_tag", "line 4: invalid category"]
    assert inv.summary()["total"] == 2  # the valid row in the bad file was not imported either


def test_csv_import_rejects_duplicates_and_missing_columns(inv):
    with pytest.raises(InvalidImport, match="1 invalid"):
        inv.import_csv("asset_tag,serial\nLT-00001,S1234\n", "it")
    dupes = "asset_tag,serial,model,category\nLT-00001,SER00001,Air,laptop\nLT-00001,SER00002,Pro,laptop\n"
    with pytest.raises(InvalidImport) as err:
        inv.import_csv(dupes, "it")
    assert err.value.errors == [
        "line 2: asset_tag LT-00001 appears 2 times in the file",
        "line 3: asset_tag LT-00001 appears 2 times in the file",
    ]


def test_csv_import_reports_existing_assets_and_real_line_numbers(inv):
    inv.create(laptop(), "it")
    text = (
        "asset_tag,serial,model,category\n"
        "\n"  # blank line: line numbers must still match the file
        "LT-00005,C02SERIAL01,Air,laptop\n"
        "LT-00001,NEWSERIAL9,Air,laptop\n"
        "LT-00006,DUPSERIAL1,Air,laptop\n"
        "LT-00007,DUPSERIAL1,Air,laptop\n"
    )
    with pytest.raises(InvalidImport) as err:
        inv.import_csv(text, "it")
    assert err.value.errors == [
        "line 4: asset_tag LT-00001 already exists",
        "line 3: serial C02SERIAL01 already exists",
        "line 5: serial DUPSERIAL1 appears 2 times in the file",
        "line 6: serial DUPSERIAL1 appears 2 times in the file",
    ]


def test_exported_file_can_be_imported_again(inv, tmp_path):
    inv.create(laptop(notes="-broken hinge"), "it")
    exported = inv.export_csv()
    assert "'-broken hinge" in exported  # escaped in the file...
    fresh = Inventory(Database(str(tmp_path / "fresh.db")))
    assert fresh.import_csv(exported, "it") == 1
    assert fresh.get("LT-00001").notes == "-broken hinge"  # ...and restored on import


def test_csv_export_neutralizes_formulas(inv):
    inv.create(laptop(notes="=HYPERLINK(evil)"), "it")
    inv.create(laptop("LT-00002", "C02SERIAL02", notes="\t=1+1"), "it")
    exported = inv.export_csv()
    assert "'=HYPERLINK(evil)" in exported
    assert "'\t=1+1" in exported
    assert exported.splitlines()[0].startswith("asset_tag,serial,model")
