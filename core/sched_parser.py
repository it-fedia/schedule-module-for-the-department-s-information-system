from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pandas as pd

from .normalize import (
    _txt,
    normalize_day,
    normalize_disc,
    normalize_kind_sched,
    normalize_room,
    normalize_teacher_name,
    normalize_time,
)

DAY_CODES = {"ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"}

KIND_LABEL_RE = re.compile(
    r"^(Лекция|Лабораторная работа|Практические и другие)\s*:\s*(.+?)\s*$",
    re.I,
)

SHORT_TEACHER_RE = re.compile(r"\b[А-ЯЁ][а-яё\-]+(?:\s+[А-ЯЁ]\.\s*[А-ЯЁ]\.|\s+[А-ЯЁ]\.)\b")
FULL_TEACHER_RE = re.compile(
    r"\b[А-ЯЁ][а-яё\-]+(?:\s+[А-ЯЁ][а-яё\-]+){1,2}\b"
)

ROOM_PATTERNS = [
    r"(?:Орджоникидзе,\s*3\s*)?ОРД\s*-\s*\d+[А-Яа-яA-Za-z]?",
    r"(?:Миклухо-Маклая,\s*6\s*)?ГК\s*-\s*\d+[А-Яа-яA-Za-z]?",
    r"ФОК\s*-?\s*\d+",
    r"ДОТ\s+ДОТ\s*-\s*\d+",
    r"ТУИС",
]
ROOM_RE = re.compile("|".join(ROOM_PATTERNS), re.I)


def _clean_text(raw: Any, keep_newlines: bool = False) -> str:
    if pd.isna(raw):
        return ""
    s = str(raw)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace("–", "-").replace("—", "-")
    s = s.replace("%", " ")
    if keep_newlines:
        s = re.sub(r"[ \t]+", " ", s)
        s = re.sub(r"\n{3,}", "\n\n", s)
    else:
        s = s.replace("\n", " ")
        s = re.sub(r"\s+", " ", s)
    return s.strip()


def _resolve_sheet_name(xls: pd.ExcelFile, preferred: str | None = None) -> str:
    if preferred and preferred in xls.sheet_names:
        return preferred
    for candidate in ["ФМиЕН", "TDSheet", "Sheet1"]:
        if candidate in xls.sheet_names:
            return candidate
    return xls.sheet_names[0]


def _detect_layout(df: pd.DataFrame, sheet_name: str) -> dict[str, Any]:
    first_cell = _txt(df.iloc[4, 0]).upper() if df.shape[0] > 5 and df.shape[1] > 0 else ""
    second_label = _txt(df.iloc[5, 1]).lower() if df.shape[0] > 6 and df.shape[1] > 1 else ""
    if sheet_name == "TDSheet" or (first_cell == "ДНИ" and second_label.startswith("часы")):
        return {
            "format": "tdsheet",
            "group_row": 5,
            "start_row": 6,
            "group_col_start": 4,
            "day_col": 0,
            "pair_col": None,
            "time_col": 1,
            "week_col": 3,
        }
    return {
        "format": "legacy",
        "group_row": 4,
        "start_row": 5,
        "group_col_start": 4,
        "day_col": 1,
        "pair_col": 2,
        "time_col": 3,
        "week_col": None,
    }


def _normalize_week_type(value: Any) -> str:
    s = _txt(value).upper()
    if not s:
        return ""
    if s.startswith("В"):
        return "В"
    if s.startswith("Н"):
        return "Н"
    return s


def _iter_schedule_rows(df: pd.DataFrame, layout: dict[str, Any]):
    current_day = ""
    current_time = ""
    current_pair: int | None = None

    for ridx in range(layout["start_row"], df.shape[0]):
        day_val = normalize_day(df.iloc[ridx, layout["day_col"]]) if layout.get("day_col") is not None else ""
        if day_val in DAY_CODES:
            if day_val != current_day:
                current_day = day_val
                current_time = ""
                current_pair = 0 if layout["format"] == "tdsheet" else None

        time_val = normalize_time(df.iloc[ridx, layout["time_col"]]) if layout.get("time_col") is not None else ""
        if time_val:
            if layout["format"] == "tdsheet":
                if time_val != current_time:
                    current_time = time_val
                    current_pair = int(current_pair or 0) + 1
            else:
                current_time = time_val

        if layout.get("pair_col") is not None:
            try:
                pair_raw = df.iloc[ridx, layout["pair_col"]]
                current_pair = int(pair_raw) if not pd.isna(pair_raw) else current_pair
            except Exception:
                pass

        week_type = _normalize_week_type(df.iloc[ridx, layout["week_col"]]) if layout.get("week_col") is not None else ""
        yield ridx, current_day, current_pair, current_time, week_type


def _extract_rooms(text: str) -> list[str]:
    s = _clean_text(text)
    out = []
    for m in ROOM_RE.finditer(s):
        room = re.sub(r"\s+", " ", m.group(0)).strip()
        if room and room not in out:
            out.append(room)
    return out


def _extract_teacher_hint(text: str) -> str:
    s = _clean_text(text)
    matches = []
    for pat in (FULL_TEACHER_RE, SHORT_TEACHER_RE):
        for m in pat.finditer(s):
            name = normalize_teacher_name(m.group(0))
            if name and name not in matches:
                matches.append(name)
    # filter obvious room-only/labels
    bad = {"Лекция", "Практические И Другие", "Лабораторная Работа"}
    matches = [m for m in matches if m not in bad]
    return " / ".join(matches[:1])


def _split_new_style_blocks(text: str) -> list[str]:
    raw = _clean_text(text, keep_newlines=True)
    if not raw:
        return []
    parts = [p.strip() for p in re.split(r"\n\s*-{5,}\s*\n", raw) if p.strip()]
    if len(parts) <= 1:
        parts = [p.strip() for p in re.split(r"(?=(?:^|\n)(?:Лекция|Лабораторная работа|Практические и другие)\s*:)", raw) if p.strip()]
    return parts


def _parse_new_style_block(block: str) -> list[dict[str, Any]]:
    raw = _clean_text(block, keep_newlines=True)
    if not raw:
        return []
    lines = [re.sub(r"\s+", " ", x).strip(" :-") for x in raw.split("\n") if re.sub(r"\s+", " ", x).strip()]
    if not lines:
        return []
    m = KIND_LABEL_RE.match(lines[0])
    if not m:
        return []
    kind_label = m.group(1).strip()
    discipline = m.group(2).strip(" :-")
    teacher_hint = ""
    rooms = []
    for line in lines[1:]:
        if not teacher_hint:
            teacher_hint = _extract_teacher_hint(line)
        for room in _extract_rooms(line):
            if room not in rooms:
                rooms.append(room)
    return [{
        "Дисциплина": discipline,
        "Вид_занятия": kind_label,
        "Аудитория": " / ".join(rooms),
        "teacher_hint": teacher_hint,
        "teacher_source": "schedule" if teacher_hint else "",
    }]


def _parse_legacy_subject(raw: Any) -> list[dict[str, Any]]:
    if pd.isna(raw) or str(raw).strip() == "":
        return []
    text = _clean_text(raw)
    if not text:
        return []
    # simple split for variants а) б)
    variants = [re.sub(r"^\s*[абвгдежз]\)\s*", "", x).strip() for x in re.split(r"(?=(?:^|[ ;/])[абвгдежз]\))", text, flags=re.I) if x.strip()]
    if not variants:
        variants = [text]
    out = []
    for v in variants:
        parts = [p.strip() for p in v.split(";") if p.strip()]
        discipline = parts[0] if parts else ""
        kind = ""
        room = ""
        teacher_hint = ""
        for p in parts[1:]:
            low = p.lower()
            if not kind and (low.startswith("лек") or low.startswith("сем") or low.startswith("пр") or low.startswith("лаб") or low.startswith("лр")):
                kind = p
                continue
            if not room:
                rooms = _extract_rooms(p)
                if rooms:
                    room = rooms[0]
                    continue
            if not teacher_hint:
                teacher_hint = _extract_teacher_hint(p)
        if discipline:
            out.append({
                "Дисциплина": discipline,
                "Вид_занятия": kind,
                "Аудитория": room,
                "teacher_hint": teacher_hint,
                "teacher_source": "",
            })
    return out


def parse_subject(raw: Any, schedule_format: str) -> list[dict[str, Any]]:
    if schedule_format == "tdsheet":
        blocks = _split_new_style_blocks(raw)
        out = []
        for b in blocks:
            parsed = _parse_new_style_block(b)
            if parsed:
                out.extend(parsed)
        return out
    return _parse_legacy_subject(raw)


def read_schedule(sched_xlsx: Path, sheet_name: str = "ФМиЕН") -> tuple[pd.DataFrame, pd.DataFrame]:
    xls = pd.ExcelFile(sched_xlsx)
    actual_sheet = _resolve_sheet_name(xls, preferred=sheet_name)
    df = pd.read_excel(xls, sheet_name=actual_sheet, header=None)
    layout = _detect_layout(df, actual_sheet)

    rows = []

    for col_idx in range(layout["group_col_start"], df.shape[1]):
        group_code = _txt(df.iloc[layout["group_row"], col_idx])
        if not group_code:
            continue

        for ridx, day, pair_val, time_val, week_type in _iter_schedule_rows(df, layout):
            raw_subject = df.iloc[ridx, col_idx]
            if not _clean_text(raw_subject):
                continue
            if not day or not time_val:
                continue

            parsed_list = parse_subject(raw_subject, layout["format"])
            for parsed in parsed_list:
                row = {
                    "День недели": day,
                    "Пара": pair_val,
                    "Время": time_val,
                    "week_type": week_type,
                    "Учебная группа": group_code,
                    "Дисциплина": _txt(parsed.get("Дисциплина")),
                    "Вид_занятия": _txt(parsed.get("Вид_занятия")),
                    "Аудитория": _txt(parsed.get("Аудитория")),
                    "teacher_hint": normalize_teacher_name(parsed.get("teacher_hint")),
                    "teacher_source": _txt(parsed.get("teacher_source")),
                    "schedule_format": layout["format"],
                }
                rows.append(row)

    parsed_df = pd.DataFrame(rows)
    if len(parsed_df) == 0:
        return pd.DataFrame(), pd.DataFrame()

    norm_df = parsed_df.copy()
    norm_df["Вид_занятия_норм"] = norm_df["Вид_занятия"].apply(normalize_kind_sched)
    norm_df = norm_df[norm_df["Вид_занятия_норм"].notna()].copy()
    norm_df["disc_key"] = norm_df["Дисциплина"].apply(normalize_disc)
    return parsed_df, norm_df
