# calendar_api/excel_export.py
"""
Генератор многолистовых .xlsx файлов на стандартной библиотеке Python (zipfile + XML),
без внешних зависимостей.
"""
import io
import zipfile
from typing import Any, List, Tuple
from xml.sax.saxutils import escape


def _col_letter(idx: int) -> str:
    res = ""
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        res = chr(65 + rem) + res
    return res


def _build_sheet_xml(rows: List[List[Any]]) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        "<sheetData>",
    ]
    for r_idx, row in enumerate(rows, start=1):
        lines.append(f'<row r="{r_idx}">')
        for c_idx, val in enumerate(row, start=1):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            if val is None:
                continue
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                lines.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                text = escape(str(val))
                lines.append(f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>')
        lines.append("</row>")
    lines.append("</sheetData></worksheet>")
    return "".join(lines)


def build_xlsx_bytes(sheets: List[Tuple[str, List[List[Any]]]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        content_types = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
            '<Default Extension="xml" ContentType="application/xml"/>',
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        ]
        wb_sheets = []
        wb_rels = []

        for idx, (title, rows) in enumerate(sheets, start=1):
            safe_title = escape(title[:31])
            content_types.append(
                f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )
            wb_sheets.append(f'<sheet name="{safe_title}" sheetId="{idx}" r:id="rId{idx}"/>')
            wb_rels.append(
                f'<Relationship Id="rId{idx}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{idx}.xml"/>'
            )
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", _build_sheet_xml(rows))

        content_types.append("</Types>")
        zf.writestr("[Content_Types].xml", "".join(content_types))

        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{''.join(wb_sheets)}</sheets></workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{''.join(wb_rels)}</Relationships>",
        )
    return buf.getvalue()


def build_finance_workbook(calendar_id: str, data: dict) -> bytes:
    s = data["stats"]
    cal_label = data.get("calendar_name") or calendar_id
    summary_rows = [
        ["Показатель", "Значение"],
        ["Локация", cal_label],
        ["Период с", s["from_date"]],
        ["Период по", s["to_date"]],
        ["Брони кортов (кол-во)", s["total_bookings"]],
        ["Доход от броней", s["bookings_earned"]],
        ["Оплаты клубных учеников", s["club_students_earned"]],
        ["Взносы тренеров-арендаторов", s["trainer_rent_earned"]],
        ["Валовый доход (total_earned)", s["total_earned"]],
        ["Возвраты", s["refunds_total"]],
        ["Расходы клуба", s["expenses_total"]],
        ["Зарплаты тренерам (выплачено)", s["salaries_total"]],
        ["Чистая прибыль (net_profit)", s["net_profit"]],
        ["Средний чек брони", s["avg_booking_check"]],
        ["Средний чек ученика", s["avg_student_payment"]],
        ["Загрузка кортов (%)", s["court_utilization_pct"]],
    ]

    daily_rows = [["Дата", "Броней", "Сумма"]] + [
        [d["date"], d["bookings_count"], d["total_earned"]] for d in s["daily"]
    ]

    stu_rows = [["ID", "Ученик", "Тренер", "Сумма", "Дата", "Метод", "Статус", "Заметка ученику", "Заметка админу"]] + [
        list(r) for r in data["student_payments"]
    ]

    rent_rows = [["ID", "Тренер", "Сумма", "Дата", "Комментарий"]] + [
        [r["id"], r.get("trainer_name") or r["trainer_id"], r["amount"], r["paid_at"], r.get("comment") or ""]
        for r in data["rent_payments"]
    ]

    exp_rows = [["ID", "Категория", "Сумма", "Дата", "Метод", "Статус", "Комментарий"]] + [
        [e["id"], e["category"], e["amount"], e["expense_date"], e.get("payment_method") or "", e["status"], e.get("comment") or ""]
        for e in data["expenses"]
    ]

    sal_rows = [["ID", "Тренер", "Сумма", "Дата", "Период с", "Период по", "Метод", "Статус", "Заметка тренеру", "Заметка админу"]] + [
        [
            p["id"],
            p.get("trainer_name") or p["trainer_id"],
            p["amount"],
            p["paid_at"],
            p.get("period_from") or "",
            p.get("period_to") or "",
            p.get("payment_method") or "",
            p["status"],
            p.get("trainer_comment") or p.get("comment") or "",
            p.get("admin_comment") or "",
        ]
        for p in data["payouts"]
    ]

    ref_rows = [["ID", "Сумма", "Дата", "Метод", "Статус", "Причина", "Комментарий"]] + [
        [r["id"], r["amount"], r["refund_date"], r.get("payment_method") or "", r["status"], r["reason"], r.get("admin_comment") or ""]
        for r in data["refunds"]
    ]

    ledger_rows = [["Дата", "Тип", "Направление", "Сумма", "Метод", "Категория", "Описание", "Комментарий"]] + [
        [
            item["date"],
            item["entry_type"],
            item["direction"],
            item["amount"],
            item.get("payment_method") or "",
            item.get("category") or "",
            item.get("title") or "",
            item.get("comment") or "",
        ]
        for item in data.get("ledger", [])
    ]

    sub_rows = [
        [
            "№", "Корт", "Группа", "Клиент", "Начало абонемента", "Окончание абонемента",
            "Дата оплаты", "Абонемент оплачен", "Сумма оплаты", "Долг",
            "Способ оплаты", "Телефон", "Комментарий",
        ]
    ] + data.get("subscriptions", [])
    total_sub_paid = sum(r[8] for r in data.get("subscriptions", []) if isinstance(r[8], (int, float)))
    total_sub_debt = sum(r[9] for r in data.get("subscriptions", []) if isinstance(r[9], (int, float)))
    sub_rows.append(["", "", "", "ИТОГО", "", "", "", "", total_sub_paid, total_sub_debt, "", "", ""])

    return build_xlsx_bytes([
        ("Сводка", summary_rows),
        ("Абонементы", sub_rows),
        ("Журнал операций", ledger_rows),
        ("Брони по дням", daily_rows),
        ("Оплаты учеников", stu_rows),
        ("Аренда тренеров", rent_rows),
        ("Расходы", exp_rows),
        ("Зарплаты", sal_rows),
        ("Возвраты", ref_rows),
    ])
