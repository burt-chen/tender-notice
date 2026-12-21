"""Combine only local, manually saved HTML pages."""
import os
from pathlib import Path
from uuid import uuid4
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
import tender_search as search

FIELDS = {
    "query_keyword": "查詢名稱", "agency": "機關名稱", "tender_id": "案號",
    "tender_name": "標案名稱", "announcement_date": "公告日期",
    "bid_deadline": "截止投標", "deadline": "徵求截止日", "budget_amount": "預算金額",
    "is_correction": "更正公告", "transmission_count": "傳輸次數",
    "tender_method": "招標方式", "procurement_category": "採購性質",
    "announcement_count": "公告次數", "detail_url": "標案連結"
}


def read_page(path, keyword, appeal):
    html = path.read_text(encoding="utf-8-sig")
    parse = search.parse_appeal_rows if appeal else search.parse_rows
    rows = parse(html, keyword)[0]
    if not rows:
        raise ValueError(f"「{keyword}」沒有可辨識的結果，請確認頁面類型及資料。")
    for row in rows:
        if not row["detail_url"].startswith(search.BASE_URL + "/"):
            row["detail_url"] = ""
    return rows


def merge(pages):
    records = {}
    for rows in pages:
        for row in rows:
            key = tuple(row.get(k, "") for k in (
                "agency", "tender_id", "tender_name", "announcement_date",
                "transmission_count", "announcement_count", "detail_url"))
            if key not in records:
                records[key] = (row.copy(), {})
            records[key][1][row["query_keyword"]] = None
    return [dict(row, query_keyword="、".join(words)) for row, words in records.values()]


def export(rows, output):
    book = Workbook()
    sheet = book.active
    sheet.title = "彙整結果"
    keys = [key for key in FIELDS if key in rows[0]]
    sheet.append([FIELDS[k] for k in keys])
    for cell, key in zip(sheet[1], keys):
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="D9EAF7")
        sheet.column_dimensions[cell.column_letter].width = {"tender_name": 55, "agency": 32, "query_keyword": 24}.get(key, 18)
    for i, row in enumerate(rows, 2):
        for j, key in enumerate(keys, 1):
            value = row.get(key, "")
            cell = sheet.cell(i, j)
            if key == "budget_amount" and value.replace(",", "").isdecimal():
                cell.value = int(value.replace(",", ""))
                cell.number_format = "#,##0"
            elif key == "detail_url" and value:
                cell.value = "開啟標案"
                cell.hyperlink = value
                cell.style = "Hyperlink"
            else:
                cell.value = value
                cell.data_type = "s"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    temp = output.with_name(uuid4().hex + ".tmp")
    try:
        book.save(temp)
        os.replace(temp, output)
    finally:
        temp.unlink(missing_ok=True)
