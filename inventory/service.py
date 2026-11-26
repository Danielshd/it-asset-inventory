"""Asset lifecycle rules: stock -> assigned -> returned -> repair -> retired, with full history."""

from __future__ import annotations

import csv
import io
import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from pydantic import ValidationError

from .db import Database
from .models import Asset, AssetIn, HistoryEntry

# Allowed manual status changes. Assigning and returning have their own actions,
# so an assigned laptop must be returned before it can go to repair or be retired.
TRANSITIONS = {
    "in_stock": {"repair", "retired"},
    "repair": {"in_stock", "retired"},
    "assigned": set(),
    "retired": set(),  # final
}
WARRANTY_WARNING_DAYS = 60
CSV_COLUMNS = ["asset_tag", "serial", "model", "category", "purchase_date", "warranty_end", "notes"]
EXPORT_COLUMNS = [*CSV_COLUMNS, "status", "assigned_to", "updated_at"]


class NotFound(LookupError):
    pass


class Conflict(ValueError):
    """The action breaks a lifecycle rule or a uniqueness rule."""


class InvalidImport(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__(f"{len(errors)} invalid row(s)")
        self.errors = errors


class Inventory:
    def __init__(self, db: Database, today: Callable[[], date] = date.today):
        self.db = db
        self.today = today

    # --- reads -----------------------------------------------------------------------

    def get(self, tag: str) -> Asset:
        rows = self.db.query("SELECT * FROM assets WHERE asset_tag = ?", (tag,))
        if not rows:
            raise NotFound(f"Asset {tag} not found")
        return to_asset(rows[0])

    def search(self, status: str | None = None, q: str | None = None, assigned_to: str | None = None):
        sql, params = "SELECT * FROM assets WHERE 1 = 1", []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if assigned_to:
            sql += " AND assigned_to = ?"
            params.append(assigned_to.lower())
        if q:
            sql += " AND (asset_tag LIKE ? OR serial LIKE ? OR model LIKE ? OR assigned_to LIKE ?)"
            params += [f"%{q}%"] * 4
        return [to_asset(r) for r in self.db.query(sql + " ORDER BY asset_tag", tuple(params))]

    def history(self, tag: str) -> list[HistoryEntry]:
        rows = self.db.query(
            "SELECT h.at, h.actor, h.action, h.detail FROM history h JOIN assets a ON a.id = h.asset_id"
            " WHERE a.asset_tag = ? ORDER BY h.id",
            (tag,),
        )
        if not rows:
            self.get(tag)  # raises NotFound for unknown tags
        return [HistoryEntry(**dict(r)) for r in rows]

    def summary(self) -> dict:
        assets = self.search()
        soon = self.today() + timedelta(days=WARRANTY_WARNING_DAYS)
        expiring = [
            {"asset_tag": a.asset_tag, "model": a.model, "warranty_end": a.warranty_end.isoformat()}
            for a in assets
            if a.status != "retired" and a.warranty_end and self.today() <= a.warranty_end <= soon
        ]
        return {
            "total": len(assets),
            "by_status": dict(Counter(a.status for a in assets)),
            "by_category": dict(Counter(a.category for a in assets)),
            "warranty_ending_soon": sorted(expiring, key=lambda e: e["warranty_end"]),
        }

    # --- changes ---------------------------------------------------------------------

    def create(self, item: AssetIn, actor: str) -> Asset:
        with self.db.transaction() as tx:
            self._insert(tx, item, actor)
        return self.get(item.asset_tag)

    def assign(self, tag: str, email: str, actor: str, note: str = "") -> Asset:
        asset = self.get(tag)
        if asset.status != "in_stock":
            raise Conflict(f"{tag} is {asset.status.replace('_', ' ')}; only in-stock assets can be assigned")
        return self._change(
            tag, "in_stock", "assigned", email.lower(), actor, "assigned", f"to {email.lower()} {note}"
        )

    def return_asset(self, tag: str, actor: str, condition: str = "ok", note: str = "") -> Asset:
        asset = self.get(tag)
        if asset.status != "assigned":
            raise Conflict(f"{tag} is not assigned to anyone")
        new_status = "in_stock" if condition == "ok" else "repair"
        detail = f"from {asset.assigned_to}, condition {condition} {note}"
        return self._change(tag, "assigned", new_status, None, actor, "returned", detail)

    def set_status(self, tag: str, status: str, actor: str, note: str = "") -> Asset:
        asset = self.get(tag)
        if status not in TRANSITIONS[asset.status]:
            raise Conflict(f"Cannot change {tag} from {asset.status} to {status}")
        detail = f"{asset.status} -> {status} {note}"
        return self._change(tag, asset.status, status, None, actor, "status_changed", detail)

    # --- CSV -------------------------------------------------------------------------

    def import_csv(self, text: str, actor: str) -> int:
        """All-or-nothing: if any row is invalid, nothing is imported and every error is listed."""
        reader = csv.DictReader(io.StringIO(text))
        missing = set(CSV_COLUMNS[:4]) - set(reader.fieldnames or [])
        if missing:
            raise InvalidImport([f"missing column(s): {', '.join(sorted(missing))}"])
        items, errors, lines = [], [], {}
        for row in reader:
            line = reader.line_num  # the real line in the file (handles blank and multi-line rows)
            clean = {k: unescape((v or "").strip()) or None for k, v in row.items() if k in CSV_COLUMNS}
            clean["notes"] = clean.get("notes") or ""
            try:
                item = AssetIn(**clean)
            except ValidationError as exc:
                fields = ", ".join(str(e["loc"][0]) if e["loc"] else e["msg"] for e in exc.errors())
                errors.append(f"line {line}: invalid {fields}")
                continue
            items.append(item)
            lines[id(item)] = line

        existing_tags = {r["asset_tag"] for r in self.db.query("SELECT asset_tag FROM assets")}
        existing_serials = {r["serial"] for r in self.db.query("SELECT serial FROM assets")}
        for field, existing in (("asset_tag", existing_tags), ("serial", existing_serials)):
            counts = Counter(getattr(i, field) for i in items)
            for item in items:
                value = getattr(item, field)
                if value in existing:
                    errors.append(f"line {lines[id(item)]}: {field} {value} already exists")
                elif counts[value] > 1:
                    errors.append(
                        f"line {lines[id(item)]}: {field} {value} appears {counts[value]} times in the file"
                    )
        if errors:
            raise InvalidImport(errors)
        with self.db.transaction() as tx:
            for item in items:
                self._insert(tx, item, actor, action="imported")
        return len(items)

    def export_csv(self) -> str:
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=EXPORT_COLUMNS)
        writer.writeheader()
        for asset in self.search():
            row = asset.model_dump()
            writer.writerow({col: safe_cell(row.get(col)) for col in EXPORT_COLUMNS})
        return out.getvalue()

    # --- helpers ---------------------------------------------------------------------

    def _insert(self, tx: sqlite3.Connection, item: AssetIn, actor: str, action: str = "created") -> None:
        now = timestamp()
        try:
            cursor = tx.execute(
                "INSERT INTO assets (asset_tag, serial, model, category, status, purchase_date,"
                " warranty_end, notes, updated_at) VALUES (?, ?, ?, ?, 'in_stock', ?, ?, ?, ?)",
                (
                    item.asset_tag,
                    item.serial,
                    item.model,
                    item.category,
                    item.purchase_date.isoformat() if item.purchase_date else None,
                    item.warranty_end.isoformat() if item.warranty_end else None,
                    item.notes,
                    now,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise Conflict(f"Asset tag {item.asset_tag} or serial {item.serial} already exists") from exc
        tx.execute(
            "INSERT INTO history (asset_id, at, actor, action, detail) VALUES (?, ?, ?, ?, ?)",
            (cursor.lastrowid, now, actor, action, item.model),
        )

    def _change(self, tag, from_status, status, assigned_to, actor, action, detail) -> Asset:
        """Update only if the asset is still in `from_status` (two people can't assign it at once)."""
        now = timestamp()
        with self.db.transaction() as tx:
            row = tx.execute("SELECT id FROM assets WHERE asset_tag = ?", (tag,)).fetchone()
            updated = tx.execute(
                "UPDATE assets SET status = ?, assigned_to = ?, updated_at = ? WHERE id = ? AND status = ?",
                (status, assigned_to, now, row["id"], from_status),
            )
            if updated.rowcount != 1:
                raise Conflict(f"{tag} was changed by someone else; reload and try again")
            tx.execute(
                "INSERT INTO history (asset_id, at, actor, action, detail) VALUES (?, ?, ?, ?, ?)",
                (row["id"], now, actor, action, detail.strip()),
            )
        return self.get(tag)


def to_asset(row: sqlite3.Row) -> Asset:
    data = dict(row)
    data.pop("id")
    return Asset(**data)


def timestamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value):
    """Prevent spreadsheet formula injection in exported CSV files (OWASP list of characters)."""
    if isinstance(value, str) and value[:1] in FORMULA_START:
        return "'" + value
    return value


def unescape(value: str) -> str:
    """Undo safe_cell on import, so an exported file can be imported again unchanged."""
    if value[:1] == "'" and value[1:2] in FORMULA_START:
        return value[1:]
    return value
