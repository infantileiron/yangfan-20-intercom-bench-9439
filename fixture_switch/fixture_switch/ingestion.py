"""CSV 导入：读数文件与确诊记录文件。

两个文件分别承载两类事实，允许分批次、乱序到达；解析阶段不做任何
覆盖写，重复读数由存储层拒绝。所有时间按 ISO-8601 解析，缺失时间
戳时使用导入时刻，保证补录顺序仍可追溯。
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from io import StringIO
from typing import TextIO

from .models import DiagnosisRecord, Label, Reading, Side
from .storage import Storage

_SIDE_ALIASES = {
    "old": Side.OLD,
    "new": Side.NEW,
    "旧": Side.OLD,
    "旧夹具": Side.OLD,
    "新": Side.NEW,
    "新夹具": Side.NEW,
}

_LABEL_ALIASES = {
    "normal": Label.NORMAL,
    "bad": Label.BAD,
    "正常": Label.NORMAL,
    "正常件": Label.NORMAL,
    "坏": Label.BAD,
    "坏件": Label.BAD,
    "故障": Label.BAD,
}


class CsvFormatError(ValueError):
    """CSV 结构或字段值不符合约定。"""


def _as_handle(source: str | TextIO) -> TextIO:
    # 字符串输入也剥离 UTF-8 BOM，与文件句柄的 utf-8-sig 行为保持一致
    if isinstance(source, str):
        return StringIO(source.lstrip("\ufeff"))
    return source


def _parse_time(raw: str | None, fallback: datetime) -> datetime:
    if raw is None or not raw.strip():
        return fallback
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise CsvFormatError(f"无法解析时间戳 {raw!r}，需要 ISO-8601") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _require_columns(fieldnames: list[str] | None, required: set[str]) -> None:
    if not fieldnames:
        raise CsvFormatError("CSV 缺少表头")
    missing = required - {name.strip() for name in fieldnames}
    if missing:
        raise CsvFormatError(f"CSV 缺少必需列：{', '.join(sorted(missing))}")


def import_readings_csv(
    storage: Storage,
    source: str | TextIO,
    *,
    imported_at: datetime | None = None,
) -> dict[str, int]:
    """导入读数 CSV。

    ``source`` 为 CSV 文本字符串或已打开的文本文件句柄；文件路径由
    调用方（CLI）自行打开，避免「路径字符串」与「单行 CSV 内容」歧义。
    表头必须包含 ``connector_id, side, value``，可选 ``received_at``。
    ``side`` 接受 old/new 及中文别名。整文件在同一事务内提交，任一行
    失败（含重复读数）则整批不入库。
    """
    moment = (imported_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    handle = _as_handle(source)
    reader = csv.DictReader(handle)
    _require_columns(reader.fieldnames, {"connector_id", "side", "value"})

    pending: list[Reading] = []
    seen: set[tuple[str, Side]] = set()
    for line_no, row in enumerate(reader, start=2):
        cid = (row.get("connector_id") or "").strip()
        side_raw = (row.get("side") or "").strip().lower()
        value_raw = (row.get("value") or "").strip()
        if not cid:
            raise CsvFormatError(f"第 {line_no} 行 connector_id 为空")
        if side_raw not in _SIDE_ALIASES:
            raise CsvFormatError(f"第 {line_no} 行 side 无法识别：{row.get('side')!r}")
        try:
            value = float(value_raw)
        except ValueError as exc:
            raise CsvFormatError(f"第 {line_no} 行 value 不是数值：{value_raw!r}") from exc
        side = _SIDE_ALIASES[side_raw]
        key = (cid, side)
        if key in seen:
            raise CsvFormatError(f"第 {line_no} 行在文件内重复：{cid} / {side.zh}")
        seen.add(key)
        pending.append(
            Reading(
                connector_id=cid,
                side=side,
                value=value,
                received_at=_parse_time(row.get("received_at"), moment),
            )
        )

    for reading in pending:
        storage.add_reading(reading)
    storage.commit()
    return {"readings": len(pending)}


def import_diagnoses_csv(
    storage: Storage,
    source: str | TextIO,
    *,
    imported_at: datetime | None = None,
) -> dict[str, int]:
    """导入确诊 CSV。

    ``source`` 为 CSV 文本字符串或已打开的文本文件句柄。
    表头必须包含 ``connector_id, label``，可选 ``observed_at``。
    确诊是追加事实：同一接头可多次出现（纠错/补录），评估时取录入序
    最新一条。录入时间由行序与导入时刻确定。
    """
    moment = (imported_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    handle = _as_handle(source)
    reader = csv.DictReader(handle)
    _require_columns(reader.fieldnames, {"connector_id", "label"})

    pending: list[DiagnosisRecord] = []
    for line_no, row in enumerate(reader, start=2):
        cid = (row.get("connector_id") or "").strip()
        label_raw = (row.get("label") or "").strip().lower()
        if not cid:
            raise CsvFormatError(f"第 {line_no} 行 connector_id 为空")
        if label_raw not in _LABEL_ALIASES:
            raise CsvFormatError(f"第 {line_no} 行 label 无法识别：{row.get('label')!r}")
        observed = _parse_time(row.get("observed_at"), moment)
        # 行序保证同文件内后录入的记录 row_id 更大
        recorded = moment if not row.get("observed_at") else observed
        pending.append(
            DiagnosisRecord(
                connector_id=cid,
                label=_LABEL_ALIASES[label_raw],
                observed_at=observed,
                recorded_at=recorded,
            )
        )

    for record in pending:
        storage.add_diagnosis(record)
    storage.commit()
    return {"diagnoses": len(pending)}
