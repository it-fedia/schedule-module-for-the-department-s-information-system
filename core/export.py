from __future__ import annotations

from copy import copy
from pathlib import Path
import re

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .normalize import _txt, normalize_day, normalize_time, normalize_disc


DAY_ORDER = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ"]
DAY_FULL = {
    "ПН": "ПОНЕДЕЛЬНИК",
    "ВТ": "ВТОРНИК",
    "СР": "СРЕДА",
    "ЧТ": "ЧЕТВЕРГ",
    "ПТ": "ПЯТНИЦА",
    "СБ": "СУББОТА",
}
PAIR_TIMES = {
    1: "9:00-10:20",
    2: "10:30-11:50",
    3: "12:00-13.20",
    4: "13:30-14.50",
    5: "15:00-16:20",
    6: "16:30-17:50",
    7: "18:00-19:20",
    8: "19:30-20:50",
    9: "21:00-22:20",
}
PAIRS_BY_DAY = {
    "ПН": range(1, 10),
    "ВТ": range(1, 10),
    "СР": range(1, 10),
    "ЧТ": range(1, 10),
    "ПТ": range(1, 10),
    "СБ": range(1, 9),
}
WEEK_ROW = {"В": "Ч", "Ч": "Ч", "Н": "З", "З": "З"}


def make_cell_text(group: pd.DataFrame) -> str:
    rows = []
    for _, r in group.iterrows():
        disc = _txt(r.get("Дисциплина_out"))
        kind = _txt(r.get("Вид_занятия_out"))
        room = _txt(r.get("Аудитория_out"))
        g = _txt(r.get("Учебная группа"))
        week_type = _txt(r.get("week_type"))

        if not disc and not g:
            continue

        prefix = f"[{week_type}] " if week_type in {"В", "Н"} else ""
        s = f"{prefix}{disc}"
        if kind:
            s += f"; {kind}"
        if room:
            s += f"; {room}"
        if g:
            s += f"; {g}"
        rows.append(s)

    rows = [x.strip() for x in rows if x.strip() and not x.strip().startswith(";")]
    rows = sorted(dict.fromkeys(rows))
    return "\n".join(rows)


def _prepare_output_df(schedule_with_teachers: pd.DataFrame) -> pd.DataFrame:
    df = schedule_with_teachers.copy()
    df["День недели"] = df["День недели"].apply(normalize_day)
    df["Время"] = df["Время"].apply(normalize_time)

    if "Дисциплина_sched" in df.columns:
        df["Дисциплина_out"] = df["Дисциплина_sched"].apply(_txt)
    else:
        df["Дисциплина_out"] = df.get("Дисциплина", "").apply(_txt) if "Дисциплина" in df.columns else ""

    df["Вид_занятия_out"] = df.get("Вид_занятия", "").apply(_txt) if "Вид_занятия" in df.columns else ""
    df["Аудитория_out"] = df.get("Аудитория", "").apply(_txt) if "Аудитория" in df.columns else ""
    if "week_type" not in df.columns:
        df["week_type"] = ""
    df["week_type"] = df["week_type"].apply(_txt)
    df["Преподаватель"] = df["Преподаватель"].apply(_txt)
    return df[df["Преподаватель"] != ""].copy()


def build_teacher_timetable(schedule_with_teachers: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    ok = _prepare_output_df(schedule_with_teachers)

    probe = ok.copy()
    probe["disc_probe"] = probe["Дисциплина_out"].apply(normalize_disc)
    probe["kind_probe"] = probe["Вид_занятия_out"].apply(_txt).str.lower().str.strip()

    conflicts = (
        probe.groupby(["День недели", "Пара", "Время", "Преподаватель"], as_index=False)
        .agg(
            count_rows=("disc_probe", "size"),
            unique_discs=("disc_probe", "nunique"),
            unique_kinds=("kind_probe", "nunique"),
        )
    )

    conflicts = conflicts[
        (conflicts["unique_discs"] > 1) |
        (conflicts["unique_kinds"] > 1)
    ].copy()

    grouped = (
        ok.groupby(["День недели", "Пара", "Время", "Преподаватель"], dropna=False)
        .apply(lambda g: make_cell_text(g), include_groups=False)
        .reset_index(name="cell")
    )

    grouped["День недели"] = pd.Categorical(grouped["День недели"], categories=DAY_ORDER, ordered=True)
    grouped["Пара"] = pd.to_numeric(grouped["Пара"], errors="coerce")
    grouped = grouped.sort_values(["День недели", "Пара", "Время"])

    pivot = grouped.pivot(
        index=["День недели", "Пара", "Время"],
        columns="Преподаватель",
        values="cell",
    ).reset_index()

    return pivot, conflicts


def _short_teacher_name(name: str) -> str:
    s = _txt(name)
    parts = s.split()
    if len(parts) >= 3:
        return f"{parts[0]} {parts[1][0]}.{parts[2][0]}."
    if len(parts) == 2 and "." not in parts[1]:
        return f"{parts[0]} {parts[1][0]}."
    return s


def _clean_room(room: str) -> str:
    s = _txt(room)
    s = re.sub(r"^Орджоникидзе,\s*3\s*", "", s, flags=re.IGNORECASE)
    return s.strip(" ,;")


def _lesson_kind(kind: str) -> str:
    s = _txt(kind)
    low = s.lower()
    if "лек" in low:
        return "Лекция"
    if "лаб" in low:
        return "Лабораторная работа"
    if "практ" in low or "сем" in low or s == "пр":
        return "Практические и другие"
    return s


def _target_cell_text(group: pd.DataFrame) -> str:
    lines = []
    group = group.copy()
    group["_disc"] = group["Дисциплина_out"].apply(_txt)
    group["_kind"] = group["Вид_занятия_out"].apply(_lesson_kind)
    group["_room"] = group["Аудитория_out"].apply(_clean_room)
    group["_group"] = group["Учебная группа"].apply(_txt) if "Учебная группа" in group.columns else ""

    for (kind, disc, room), part in group.groupby(["_kind", "_disc", "_room"], dropna=False, sort=False):
        if not disc and not part["_group"].any():
            continue
        groups = [x for x in part["_group"].tolist() if x]
        groups = list(dict.fromkeys(groups))
        s = ""
        if kind:
            s += f"{kind}: "
        s += disc
        if room:
            s += f" {room}"
        if groups:
            s += f"; {', '.join(groups)} /"
        lines.append(re.sub(r"\s+", " ", s).strip())

    return "\n".join(x for x in lines if x)


def _teacher_chunks(teachers: list[str], per_sheet: int) -> list[list[str]]:
    if not teachers:
        return [[]]
    return [teachers[i:i + per_sheet] for i in range(0, len(teachers), per_sheet)]


def _style_sheet(ws, max_col: int):
    thin = Side(style="thin", color="000000")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill("solid", fgColor="F2F2F2")

    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, min_col=1, max_col=max_col):
        for cell in row:
            cell.border = border
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.font = Font(name="Times New Roman", size=9)

    for r in range(1, 6):
        for c in range(1, max_col + 1):
            ws.cell(r, c).fill = header_fill
            ws.cell(r, c).font = Font(name="Times New Roman", size=10, bold=True)

    ws.row_dimensions[1].height = 80.25
    ws.row_dimensions[2].height = 29.25
    ws.row_dimensions[3].height = 24
    ws.row_dimensions[4].height = 24
    ws.row_dimensions[5].height = 20.25
    for r in range(6, ws.max_row + 1):
        ws.row_dimensions[r].height = 30

    ws.column_dimensions["A"].width = 6.9
    ws.column_dimensions["B"].width = 5.1
    ws.column_dimensions["C"].width = 16.2
    ws.column_dimensions["D"].width = 4.8
    for c in range(5, max_col + 1):
        ws.column_dimensions[get_column_letter(c)].width = 37.7

    ws.freeze_panes = "E6"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


def _copy_template_style(src_cell, dst_cell):
    dst_cell.font = copy(src_cell.font)
    dst_cell.fill = copy(src_cell.fill)
    dst_cell.border = copy(src_cell.border)
    dst_cell.alignment = copy(src_cell.alignment)
    dst_cell.number_format = src_cell.number_format


def _write_header(ws, teachers: list[str], max_col: int):
    title_end = max(4, max_col)
    if max_col >= 15:
        sched_start, sched_end = 7, 10
        uni_start, uni_end = max_col - 7, max_col
    else:
        sched_start, sched_end = 5, min(8, max_col)
        uni_start, uni_end = min(9, max_col), max_col

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=4)
    if sched_start <= sched_end:
        ws.merge_cells(start_row=1, start_column=sched_start, end_row=1, end_column=sched_end)
    if uni_start <= uni_end:
        ws.merge_cells(start_row=1, start_column=uni_start, end_row=1, end_column=uni_end)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=title_end)
    ws.merge_cells(start_row=3, start_column=1, end_row=4, end_column=1)
    ws.merge_cells(start_row=3, start_column=2, end_row=4, end_column=2)
    ws.merge_cells(start_row=3, start_column=3, end_row=3, end_column=4)
    ws.merge_cells(start_row=4, start_column=3, end_row=4, end_column=4)

    # ws.cell(1, sched_start).value = "РАСПИСАНИЕ"
    ws.cell(1, uni_start).value = "Российский университет дружбы народов \nим. Патриса Лумумбы   "
    ws["A2"] = "Расписание учебных занятий факультета физико-математических и естественных наук на второе полугодие 2025/2026 учебного года"
    ws["A3"] = "ДНИ"
    ws["B3"] = "Пары"
    ws["C3"] = "Группы"
    ws["C4"] = "Часы"

    for c in range(1, max_col + 1):
        ws.cell(5, c).value = c
    for idx, teacher in enumerate(teachers, start=5):
        ws.cell(3, idx).value = _short_teacher_name(teacher)

def _write_time_grid(ws) -> dict[tuple[str, int, str], int]:
    row_map = {}
    row = 6
    for day in DAY_ORDER:
        start_day_row = row
        for pair in PAIRS_BY_DAY[day]:
            ws.merge_cells(start_row=row, start_column=2, end_row=row + 1, end_column=2)
            ws.merge_cells(start_row=row, start_column=3, end_row=row + 1, end_column=3)
            ws.cell(row, 2).value = pair
            ws.cell(row, 3).value = PAIR_TIMES[pair]
            ws.cell(row, 4).value = "Ч"
            ws.cell(row + 1, 4).value = "З"
            row_map[(day, pair, "Ч")] = row
            row_map[(day, pair, "З")] = row + 1
            row += 2
        ws.merge_cells(start_row=start_day_row, start_column=1, end_row=row - 1, end_column=1)
        ws.cell(start_day_row, 1).value = DAY_FULL[day]
    return row_map


def _build_lesson_map(ok: pd.DataFrame) -> dict[tuple[str, int, str, str], str]:
    work = ok.copy()
    work["_day"] = work["День недели"].apply(normalize_day)
    work["_pair"] = pd.to_numeric(work["Пара"], errors="coerce").astype("Int64")
    work["_week_row"] = work["week_type"].apply(lambda x: WEEK_ROW.get(_txt(x), ""))
    out = {}

    for keys, part in work.dropna(subset=["_pair"]).groupby(["_day", "_pair", "Преподаватель", "_week_row"], dropna=False, sort=False):
        day, pair, teacher, week_row = keys
        if day not in DAY_ORDER or int(pair) not in PAIR_TIMES:
            continue
        text = _target_cell_text(part)
        if not text:
            continue
        if week_row:
            out[(day, int(pair), week_row, teacher)] = text
        else:
            out[(day, int(pair), "", teacher)] = text
    return out


def save_department_timetable(
    schedule_with_teachers: pd.DataFrame,
    output_path: str | Path,
    teachers_per_sheet: int | None = None,
) -> None:
    ok = _prepare_output_df(schedule_with_teachers)
    teachers = sorted([t for t in ok["Преподаватель"].dropna().unique().tolist() if _txt(t)])

    if teachers_per_sheet is None or teachers_per_sheet <= 0:
        chunks = [teachers]
    else:
        chunks = _teacher_chunks(teachers, teachers_per_sheet)

    lesson_map = _build_lesson_map(ok)

    wb = Workbook()
    wb.remove(wb.active)

    for sheet_idx, chunk in enumerate(chunks, start=1):
        sheet_name = "Расписание" if len(chunks) == 1 else str(sheet_idx)
        ws = wb.create_sheet(sheet_name)
        max_col = max(4 + len(chunk), 12)
        _write_header(ws, chunk, max_col)
        row_map = _write_time_grid(ws)
        _style_sheet(ws, max_col)

        for t_idx, teacher in enumerate(chunk, start=5):
            for day in DAY_ORDER:
                for pair in PAIRS_BY_DAY[day]:
                    both_text = lesson_map.get((day, int(pair), "", teacher), "")
                    ch_text = lesson_map.get((day, int(pair), "Ч", teacher), "")
                    z_text = lesson_map.get((day, int(pair), "З", teacher), "")
                    ch_row = row_map[(day, int(pair), "Ч")]
                    z_row = row_map[(day, int(pair), "З")]

                    if both_text:
                        ws.cell(ch_row, t_idx).value = both_text
                        ws.merge_cells(start_row=ch_row, start_column=t_idx, end_row=z_row, end_column=t_idx)
                        continue

                    if ch_text and z_text and ch_text == z_text:
                        ws.cell(ch_row, t_idx).value = ch_text
                        ws.merge_cells(start_row=ch_row, start_column=t_idx, end_row=z_row, end_column=t_idx)
                    else:
                        if ch_text:
                            ws.cell(ch_row, t_idx).value = ch_text
                        if z_text:
                            ws.cell(z_row, t_idx).value = z_text

        _style_sheet(ws, max_col)

    wb.save(output_path)
