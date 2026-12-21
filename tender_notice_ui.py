from __future__ import annotations

import argparse
import json
import tkinter as tk
import webbrowser
import subprocess
import sys
from uuid import uuid4
import saved_results
from query_cache import QueryCache
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from urllib.parse import urlencode

import tender_search


APP_DIR = Path(__file__).resolve().parent
KEYWORDS_FILE = APP_DIR / "keywords.json"


class TenderNoticeApp(ttk.Frame):
    def __init__(self, master: tk.Misc | None = None) -> None:
        super().__init__(master)

        self.queries = {}
        self.windows = {}
        self.browser_host = None
        self.pages = {}
        self.dirty = set()
        self.merged_rows = {}
        self.results = {}
        self.output_dir = KEYWORDS_FILE.parent / "標案彙整" / f"{datetime.now():%Y%m%d_%H%M%S_%f}"
        self.cache = QueryCache(self.output_dir)
        self.bind("<Destroy>", self._cleanup_session, add="+")
        self.status_icons = {}
        for label, color in (("未開啟", "#8993A1"), ("開啟中", "#159653"),
                             ("已關閉", "#DC4141"), ("開啟失敗", "#E88A12")):
            icon = tk.PhotoImage(master=self, width=18, height=16)
            for y in range(16):
                for x in range(16):
                    if (x - 7.5) ** 2 + (y - 7.5) ** 2 <= 42:
                        icon.put(color, (x, y))
            self.status_icons[label] = icon
        self.saved_categories = self._load_keyword_categories()
        self.saved_keywords = self._all_saved_keywords()

        self._build_style()
        self._build_ui()
        self.poll_job = self.after(800, self._poll_saved)

    def _cleanup_session(self, event):
        if event.widget is not self:
            return
        self.after_cancel(self.poll_job)
        for proc in {entry[0] for entry in self.windows.values()}:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        try:
            self.cache.close()
        except OSError as exc:
            print(f"暫存資料尚未清除，下次啟動將重試：{exc}", file=sys.stderr)

    def _build_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Treeview", rowheight=28)
        style.configure("Primary.TButton", padding=(14, 6))

    def _build_ui(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        title_bar = ttk.Frame(self, padding=(14, 12, 14, 6))
        title_bar.grid(row=0, column=0, sticky="ew")
        title_bar.columnconfigure(0, weight=1)
        ttk.Label(title_bar, text="政府電子採購網標案批次查詢",
                  font=("Microsoft JhengHei UI", 16, "bold")).grid(row=0, column=0, sticky="w")
        self.status_var = tk.StringVar(value="準備就緒")
        ttk.Label(title_bar, textvariable=self.status_var, foreground="#555").grid(row=0, column=1, sticky="e")

        notebook = ttk.Notebook(self)
        notebook.grid(row=1, column=0, sticky="nsew", padx=14, pady=(4, 12))
        self.query_tab = ttk.Frame(notebook, padding=12)
        self.appeal_tab = ttk.Frame(notebook, padding=12)
        self.manage_tab = ttk.Frame(notebook, padding=12)
        notebook.add(self.query_tab, text="招標查詢")
        notebook.add(self.appeal_tab, text="公開徵求查詢")
        self.notebook = notebook
        self.result_panels = {}
        notebook.add(self.manage_tab, text="關鍵字管理")

        self.query_tab.columnconfigure(0, weight=1)
        self.query_tab.columnconfigure(1, weight=1)
        self.query_tab.rowconfigure(4, weight=1)

        query_category_box = ttk.Frame(self.query_tab)
        query_category_box.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        query_category_box.columnconfigure(0, weight=1)
        ttk.Label(query_category_box, text="選分類（可多選，再從右側挑選標案名稱）").grid(row=0, column=0, sticky="w")
        query_category_frame = ttk.Frame(query_category_box)
        query_category_frame.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        query_category_frame.columnconfigure(0, weight=1)
        self.query_category_listbox = tk.Listbox(
            query_category_frame,
            height=6,
            selectmode=tk.EXTENDED,
            exportselection=False,
            font=("Microsoft JhengHei UI", 10),
        )
        self.query_category_listbox.grid(row=0, column=0, sticky="nsew")
        self.query_category_listbox.bind("<<ListboxSelect>>", lambda _event: self._refresh_query_keyword_listbox())
        self.query_category_listbox.bind(
            "<Button-1>",
            lambda event: self._toggle_category_selection(self.query_category_listbox, event, self._refresh_query_keyword_listbox),
        )
        query_category_scroll = ttk.Scrollbar(query_category_frame, orient="vertical", command=self.query_category_listbox.yview)
        query_category_scroll.grid(row=0, column=1, sticky="ns")
        self.query_category_listbox.configure(yscrollcommand=query_category_scroll.set)
        query_category_actions = ttk.Frame(query_category_box)
        query_category_actions.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        ttk.Button(query_category_actions, text="全選分類", command=self.select_all_categories).pack(side=tk.LEFT)
        ttk.Button(query_category_actions, text="取消分類", command=self.clear_category_selection).pack(side=tk.LEFT, padx=(6, 0))

        query_keyword_box = ttk.Frame(self.query_tab)
        query_keyword_box.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        query_keyword_box.columnconfigure(0, weight=1)
        ttk.Label(query_keyword_box, text="標案名稱（點選可多選，再點一次取消）").grid(row=0, column=0, sticky="w")
        query_keyword_frame = ttk.Frame(query_keyword_box)
        query_keyword_frame.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        query_keyword_frame.columnconfigure(0, weight=1)
        self.query_keyword_listbox = tk.Listbox(
            query_keyword_frame,
            height=6,
            selectmode=tk.MULTIPLE,
            exportselection=False,
            font=("Microsoft JhengHei UI", 10),
        )
        self.query_keyword_listbox.grid(row=0, column=0, sticky="nsew")
        query_keyword_scroll = ttk.Scrollbar(query_keyword_frame, orient="vertical", command=self.query_keyword_listbox.yview)
        query_keyword_scroll.grid(row=0, column=1, sticky="ns")
        self.query_keyword_listbox.configure(yscrollcommand=query_keyword_scroll.set)
        ttk.Label(
            query_keyword_box,
            text="未點選名稱時查整個分類，另加下方臨時名稱。按「開始查詢」會用內建瀏覽器開啟全部查詢。下拉選單只適用於重新開啟頁面。",
            foreground="#666",
            wraplength=520,
        ).grid(row=2, column=0, sticky="ew", pady=(6, 0))

        manual_box = ttk.Frame(self.query_tab)
        manual_box.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        manual_box.columnconfigure(0, weight=1)
        ttk.Label(manual_box, text="臨時標案名稱（一行一個，不會存入 JSON）").grid(row=0, column=0, sticky="w")
        self.keyword_text = tk.Text(manual_box, height=3, wrap="word", font=("Microsoft JhengHei UI", 10))
        self.keyword_text.grid(row=1, column=0, sticky="ew", pady=(4, 0))

        self.manage_tab.columnconfigure(0, weight=1)
        self.manage_tab.columnconfigure(1, weight=1)
        self.manage_tab.rowconfigure(0, weight=1)
        manage_category_box = ttk.Frame(self.manage_tab)
        manage_category_box.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        manage_category_box.columnconfigure(0, weight=1)
        ttk.Label(manage_category_box, text="分類").grid(row=0, column=0, sticky="w")
        manage_category_frame = ttk.Frame(manage_category_box)
        manage_category_frame.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        manage_category_frame.columnconfigure(0, weight=1)
        self.manage_category_listbox = tk.Listbox(
            manage_category_frame,
            height=6,
            selectmode=tk.BROWSE,
            exportselection=False,
            font=("Microsoft JhengHei UI", 10),
        )
        self.manage_category_listbox.grid(row=0, column=0, sticky="nsew")
        self.manage_category_listbox.bind("<<ListboxSelect>>", lambda _event: self._refresh_manage_keyword_listbox())
        manage_category_scroll = ttk.Scrollbar(manage_category_frame, orient="vertical", command=self.manage_category_listbox.yview)
        manage_category_scroll.grid(row=0, column=1, sticky="ns")
        self.manage_category_listbox.configure(yscrollcommand=manage_category_scroll.set)
        manage_category_actions = ttk.Frame(manage_category_box)
        manage_category_actions.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        ttk.Button(manage_category_actions, text="新增分類", command=self.add_category_dialog).pack(side=tk.LEFT)
        ttk.Button(manage_category_actions, text="刪除選取分類", command=self.delete_selected_categories).pack(side=tk.LEFT, padx=(6, 0))

        manage_keyword_box = ttk.Frame(self.manage_tab)
        manage_keyword_box.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        manage_keyword_box.columnconfigure(0, weight=1)
        ttk.Label(manage_keyword_box, text="選取分類內的關鍵字").grid(row=0, column=0, sticky="w")
        manage_keyword_frame = ttk.Frame(manage_keyword_box)
        manage_keyword_frame.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        manage_keyword_frame.columnconfigure(0, weight=1)
        self.manage_keyword_listbox = tk.Listbox(
            manage_keyword_frame,
            height=6,
            selectmode=tk.EXTENDED,
            exportselection=False,
            font=("Microsoft JhengHei UI", 10),
        )
        self.manage_keyword_listbox.grid(row=0, column=0, sticky="nsew")
        manage_keyword_scroll = ttk.Scrollbar(manage_keyword_frame, orient="vertical", command=self.manage_keyword_listbox.yview)
        manage_keyword_scroll.grid(row=0, column=1, sticky="ns")
        self.manage_keyword_listbox.configure(yscrollcommand=manage_keyword_scroll.set)
        manage_keyword_actions = ttk.Frame(manage_keyword_box)
        manage_keyword_actions.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        ttk.Button(manage_keyword_actions, text="新增關鍵字到選取分類", command=self.add_keyword_dialog).pack(side=tk.LEFT)
        ttk.Button(manage_keyword_actions, text="刪除選取關鍵字", command=self.delete_selected_keywords).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(manage_keyword_actions, text="匯入關鍵字", command=self.import_keywords).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(manage_keyword_actions, text="匯出關鍵字", command=self.export_keywords).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Label(
            self.manage_tab,
            text="管理頁只負責維護 keywords.json；回到「查詢」分頁選分類後即可查詢。",
            foreground="#666",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))

        self._refresh_category_listboxes()
        self._refresh_query_keyword_listbox()
        self._refresh_manage_keyword_listbox()

        option_row = ttk.LabelFrame(self.query_tab, text="日期條件", padding=10)
        option_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        self.date_type = tk.StringVar(value="range")
        ttk.Radiobutton(option_row, text="當日", variable=self.date_type, value="today",
                        command=self._toggle_date_entries).pack(side=tk.LEFT)
        ttk.Radiobutton(option_row, text="等標期內", variable=self.date_type, value="period",
                        command=self._toggle_date_entries).pack(side=tk.LEFT, padx=(12, 0))
        ttk.Radiobutton(option_row, text="日期區間", variable=self.date_type, value="range",
                        command=self._toggle_date_entries).pack(side=tk.LEFT, padx=(12, 0))

        ttk.Label(option_row, text="起日").pack(side=tk.LEFT, padx=(22, 4))
        default_start, default_end = self._recent_date_range()
        self.start_date_var = tk.StringVar(value=default_start)
        self.start_date_entry = ttk.Entry(option_row, width=14, textvariable=self.start_date_var)
        self.start_date_entry.pack(side=tk.LEFT)
        ttk.Label(option_row, text="迄日").pack(side=tk.LEFT, padx=(10, 4))
        self.end_date_var = tk.StringVar(value=default_end)
        self.end_date_entry = ttk.Entry(option_row, width=14, textvariable=self.end_date_var)
        self.end_date_entry.pack(side=tk.LEFT)
        ttk.Button(option_row, text="最近 3 天", command=self.apply_recent_dates).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Label(option_row, text="日期請用西元，例如 2026/07/06；民國年也可自動轉換",
                  foreground="#666").pack(side=tk.LEFT, padx=(10, 0))

        self.tree = self._query_table(self.query_tab, self.start_search)
        self._toggle_date_entries()
        self._build_appeal_tab()

    def _recent_date_range(self) -> tuple[str, str]:
        today = datetime.now()
        start = today - timedelta(days=2)
        return start.strftime("%Y/%m/%d"), today.strftime("%Y/%m/%d")

    def apply_recent_dates(self) -> None:
        start, end = self._recent_date_range()
        self.date_type.set("range")
        self.start_date_var.set(start)
        self.end_date_var.set(end)
        self._toggle_date_entries()

    def _load_keyword_categories(self) -> dict[str, list[str]]:
        if not KEYWORDS_FILE.exists():
            self._save_categories(
                {
                    "土地地政": ["土地", "地政"],
                    "資訊維護": ["資訊", "維護"],
                }
            )
        try:
            data = json.loads(KEYWORDS_FILE.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return {}

        categories: dict[str, list[str]] = {}
        if isinstance(data, list):
            categories["未分類"] = self._unique_keywords(str(item) for item in data)
        elif isinstance(data, dict):
            raw_categories = data.get("categories", {})
            if isinstance(raw_categories, dict):
                for name, values in raw_categories.items():
                    if isinstance(values, list):
                        categories[str(name)] = self._unique_keywords(values)
            elif isinstance(raw_categories, list):
                for item in raw_categories:
                    if isinstance(item, dict):
                        name = str(item.get("name", "")).strip()
                        values = item.get("keywords", [])
                        if name and isinstance(values, list):
                            categories[name] = self._unique_keywords(values)

            legacy_keywords = data.get("keywords", [])
            if isinstance(legacy_keywords, list) and legacy_keywords:
                categories.setdefault("未分類", [])
                categories["未分類"] = self._unique_keywords(
                    [*categories["未分類"], *legacy_keywords]
                )

        return {name: values for name, values in categories.items() if name}

    def _save_categories(self, categories: dict[str, list[str]]) -> None:
        data = {
            "categories": {
                name: self._unique_keywords(values)
                for name, values in categories.items()
                if name.strip()
            }
        }
        KEYWORDS_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _all_saved_keywords(self) -> list[str]:
        keywords = []
        for values in self.saved_categories.values():
            keywords.extend(values)
        return self._unique_keywords(keywords)

    def _unique_keywords(self, values) -> list[str]:
        seen = set()
        keywords = []
        for value in values:
            keyword = str(value).strip()
            if keyword and keyword not in seen:
                seen.add(keyword)
                keywords.append(keyword)
        return keywords

    def _selected_query_categories(self) -> list[str]:
        return [
            self.query_category_listbox.get(index)
            for index in self.query_category_listbox.curselection()
        ]

    def _selected_manage_categories(self) -> list[str]:
        selected = [
            self.manage_category_listbox.get(index)
            for index in self.manage_category_listbox.curselection()
        ]
        return selected[:1]

    def _toggle_category_selection(self, listbox: tk.Listbox, event, refresh) -> str:
        """單擊切換分類選取狀態（可單選或多選），再點一次即可取消。"""
        index = listbox.nearest(event.y)
        bbox = listbox.bbox(index)
        if bbox is None:
            return "break"
        top, height = bbox[1], bbox[3]
        if event.y < top or event.y > top + height:
            return "break"
        if index in listbox.curselection():
            listbox.selection_clear(index)
        else:
            listbox.selection_set(index)
        refresh()
        return "break"

    def _refresh_category_listboxes(self) -> None:
        query_selected = set(getattr(self, "_selected_query_categories", lambda: [])())
        manage_selected = set(getattr(self, "_selected_manage_categories", lambda: [])())
        has_appeal = hasattr(self, "appeal_category_listbox")
        appeal_selected = set(self._selected_appeal_categories()) if has_appeal else set()
        self.query_category_listbox.delete(0, tk.END)
        self.manage_category_listbox.delete(0, tk.END)
        if has_appeal:
            self.appeal_category_listbox.delete(0, tk.END)
        for name in self.saved_categories:
            self.query_category_listbox.insert(tk.END, name)
            self.manage_category_listbox.insert(tk.END, name)
            if has_appeal:
                self.appeal_category_listbox.insert(tk.END, name)
        for index, name in enumerate(self.saved_categories):
            if name in query_selected:
                self.query_category_listbox.selection_set(index)
            if name in manage_selected:
                self.manage_category_listbox.selection_set(index)
            if has_appeal and name in appeal_selected:
                self.appeal_category_listbox.selection_set(index)
        if has_appeal:
            self._refresh_appeal_keyword_listbox()

    def _refresh_query_keyword_listbox(self) -> None:
        self.query_keyword_listbox.delete(0, tk.END)
        # 只有選取分類才帶出該分類的標案名稱；沒選分類就清空
        keywords: list[str] = []
        for category in self._selected_query_categories():
            keywords.extend(self.saved_categories.get(category, []))
        for keyword in self._unique_keywords(keywords):
            self.query_keyword_listbox.insert(tk.END, keyword)

    def _refresh_manage_keyword_listbox(self) -> None:
        self.manage_keyword_listbox.delete(0, tk.END)
        keywords = []
        for category in self._selected_manage_categories():
            keywords.extend(self.saved_categories.get(category, []))
        for keyword in self._unique_keywords(keywords):
            self.manage_keyword_listbox.insert(tk.END, keyword)

    def select_all_categories(self) -> None:
        self.query_category_listbox.selection_set(0, tk.END)
        self._refresh_query_keyword_listbox()

    def clear_category_selection(self) -> None:
        self.query_category_listbox.selection_clear(0, tk.END)
        self.query_keyword_listbox.selection_clear(0, tk.END)
        self._refresh_query_keyword_listbox()

    def add_category_dialog(self) -> None:
        name = simpledialog.askstring("新增分類", "請輸入分類名稱：", parent=self)
        if name is None:
            return
        category = name.strip()
        if not category:
            return
        if category in self.saved_categories:
            messagebox.showinfo("分類已存在", f"「{category}」已經存在。")
            return

        raw = simpledialog.askstring(
            "分類關鍵字",
            "請輸入此分類的關鍵字，可用逗號或空白分隔：",
            parent=self,
        )
        keywords = self._split_keywords(raw or "")
        self.saved_categories[category] = keywords
        self.saved_keywords = self._all_saved_keywords()
        self._save_categories(self.saved_categories)
        self._refresh_category_listboxes()
        self.manage_category_listbox.selection_clear(0, tk.END)
        index = list(self.saved_categories).index(category)
        self.manage_category_listbox.selection_set(index)
        self._refresh_manage_keyword_listbox()
        self._refresh_query_keyword_listbox()
        self.status_var.set(f"已新增分類：{category}")

    def delete_selected_categories(self) -> None:
        names = self._selected_manage_categories()
        if not names:
            messagebox.showinfo("尚未選取", "請先選取要刪除的分類。")
            return
        if not messagebox.askyesno("刪除分類", f"確定刪除分類：{'、'.join(names)}？"):
            return
        for name in names:
            self.saved_categories.pop(name, None)
        self.saved_keywords = self._all_saved_keywords()
        self._save_categories(self.saved_categories)
        self._refresh_category_listboxes()
        self._refresh_query_keyword_listbox()
        self._refresh_manage_keyword_listbox()
        self.status_var.set("已更新 keywords.json")

    def add_keyword_dialog(self) -> None:
        selected_categories = self._selected_manage_categories()
        if not selected_categories:
            messagebox.showinfo("請先選分類", "請先選取要加入關鍵字的分類。")
            return
        target_category = selected_categories[0]
        value = simpledialog.askstring(
            "新增關鍵字",
            f"將關鍵字加入分類：{target_category}\n\n"
            "請輸入關鍵字，可用逗號、頓號、空白或換行分隔：",
            parent=self,
        )
        if value is None:
            return
        keywords = self._split_keywords(value)
        if not keywords:
            return
        current = self.saved_categories.setdefault(target_category, [])
        self.saved_categories[target_category] = self._unique_keywords([*current, *keywords])
        self.saved_keywords = self._all_saved_keywords()
        self._save_categories(self.saved_categories)
        self._refresh_query_keyword_listbox()
        self._refresh_manage_keyword_listbox()
        self._refresh_appeal_keyword_listbox()
        self.status_var.set(f"已加入關鍵字：{'、'.join(keywords)}")

    def delete_selected_keywords(self) -> None:
        selected_categories = self._selected_manage_categories()
        if not selected_categories:
            messagebox.showinfo("請先選分類", "請先選取分類，再刪除該分類內的關鍵字。")
            return
        target_category = selected_categories[0]
        selected = set(self.manage_keyword_listbox.curselection())
        if not selected:
            messagebox.showinfo("尚未選取", "請先選取要刪除的關鍵字。")
            return
        names = [self.manage_keyword_listbox.get(index) for index in sorted(selected)]
        if not messagebox.askyesno("刪除關鍵字", f"確定從「{target_category}」刪除：{'、'.join(names)}？"):
            return
        self.saved_categories[target_category] = [
            keyword for keyword in self.saved_categories.get(target_category, [])
            if keyword not in names
        ]
        self.saved_keywords = self._all_saved_keywords()
        self._save_categories(self.saved_categories)
        self._refresh_query_keyword_listbox()
        self._refresh_manage_keyword_listbox()
        self._refresh_appeal_keyword_listbox()
        self.status_var.set("已更新 keywords.json")

    def import_keywords(self) -> None:
        path = filedialog.askopenfilename(
            title="匯入關鍵字 JSON",
            filetypes=[("JSON 檔案", "*.json"), ("所有檔案", "*.*")],
        )
        if not path:
            return
        try:
            categories = self._read_categories_file(Path(path))
        except ValueError as exc:
            messagebox.showerror("匯入失敗", str(exc))
            return
        if not categories:
            messagebox.showwarning("沒有資料", "選取的 JSON 沒有可匯入的分類或關鍵字。")
            return
        if not messagebox.askyesno(
            "匯入關鍵字",
            "匯入後會覆蓋目前的 keywords.json。\n\n確定要匯入嗎？",
        ):
            return
        self.saved_categories = categories
        self.saved_keywords = self._all_saved_keywords()
        self._save_categories(self.saved_categories)
        self._refresh_category_listboxes()
        self._refresh_query_keyword_listbox()
        self._refresh_manage_keyword_listbox()
        self.status_var.set(f"已匯入：{path}")

    def export_keywords(self) -> None:
        default_name = f"關鍵字分類_{datetime.now():%Y%m%d_%H%M%S}.json"
        path = filedialog.asksaveasfilename(
            title="匯出關鍵字 JSON",
            defaultextension=".json",
            initialfile=default_name,
            filetypes=[("JSON 檔案", "*.json"), ("所有檔案", "*.*")],
        )
        if not path:
            return
        data = {
            "categories": {
                name: self._unique_keywords(values)
                for name, values in self.saved_categories.items()
            }
        }
        Path(path).write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.status_var.set(f"已匯出：{path}")
        messagebox.showinfo("匯出完成", "關鍵字分類已匯出。")

    def _read_categories_file(self, path: Path) -> dict[str, list[str]]:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"無法讀取 JSON：{exc}") from exc

        categories: dict[str, list[str]] = {}
        if isinstance(data, list):
            categories["未分類"] = self._unique_keywords(data)
        elif isinstance(data, dict):
            raw_categories = data.get("categories", {})
            if isinstance(raw_categories, dict):
                for name, values in raw_categories.items():
                    if isinstance(values, list):
                        categories[str(name).strip()] = self._unique_keywords(values)
            elif isinstance(raw_categories, list):
                for item in raw_categories:
                    if isinstance(item, dict):
                        name = str(item.get("name", "")).strip()
                        values = item.get("keywords", [])
                        if isinstance(values, list):
                            categories[name] = self._unique_keywords(values)

            legacy_keywords = data.get("keywords", [])
            if isinstance(legacy_keywords, list):
                categories["未分類"] = self._unique_keywords(legacy_keywords)
        else:
            raise ValueError("JSON 格式不支援，請使用 categories 或 keywords 格式。")

        return {
            name: values
            for name, values in categories.items()
            if name and values
        }

    def _split_keywords(self, value: str) -> list[str]:
        normalized = value.replace("，", ",").replace("、", ",").replace("\n", ",")
        parts = []
        for chunk in normalized.split(","):
            parts.extend(chunk.split())
        return self._unique_keywords(parts)

    def _toggle_date_entries(self) -> None:
        enabled = self.date_type.get() == "range"
        state = "normal" if enabled else "disabled"
        self.start_date_entry.configure(state=state)
        self.end_date_entry.configure(state=state)

    def _keywords(self) -> list[str]:
        box = self.query_keyword_listbox
        selected = [box.get(i) for i in box.curselection()] or list(box.get(0, tk.END))
        manual = []
        for line in self.keyword_text.get("1.0", "end").splitlines():
            manual.append(line.strip())
        return self._unique_keywords([*selected, *manual])

    def start_search(self) -> None:
        keywords = self._keywords()
        if not keywords:
            messagebox.showwarning("缺少關鍵字", "請先選取分類或輸入臨時標案名稱。")
            return
        args = self._make_args()
        if args.date_type == "range":
            try:
                start, end = [
                    datetime.strptime(tender_search.normalize_roc_date(value), "%Y/%m/%d")
                    for value in (args.start_date, args.end_date)
                ]
            except ValueError:
                messagebox.showwarning("日期錯誤", "請輸入有效日期，例如 2026/12/21。")
                return
            if start > end:
                messagebox.showwarning("日期錯誤", "起日不得晚於迄日。")
                return

        label = {"today": "當日", "period": "等標期內", "range": "日期區間"}[args.date_type]
        dates = (start.strftime("%Y/%m/%d"), end.strftime("%Y/%m/%d")) if args.date_type == "range" else ("", "")
        self._populate(self.tree, keywords, "招標查詢", label, dates, tender_search.SEARCH_URL,
                       lambda word: tender_search.build_params(word, args))

    def _make_args(self) -> argparse.Namespace:
        return argparse.Namespace(
            page_size=100,
            firstSearch="true",
            searchType="basic",
            isBinding="N",
            isLogIn="N",
            org_name="",
            org_id="",
            tender_id="",
            tender_type="TENDER_DECLARATION",
            tender_way="TENDER_WAY_ALL_DECLARATION",
            date_type=self.date_type.get(),
            start_date=self.start_date_var.get().strip(),
            end_date=self.end_date_var.get().strip(),
            category="",
            policy_advocacy="",
            delay=0.45,
            timeout=30,
            verify_ssl=False,
            no_dedupe=False,
        )

    def _build_results(self, parent, panes, kind):
        panel = ttk.Frame(panes)
        bar = ttk.Frame(panel)
        bar.pack(fill="x", pady=(4, 6))
        info = tk.StringVar(value="等待儲存查詢結果")
        filters = [widget for row in range(3) for widget in parent.grid_slaves(row=row)]

        def toggle_filters():
            hide = bool(filters[0].grid_info())
            for widget in filters:
                if hide:
                    widget.grid_remove()
                else:
                    widget.grid()
            toggle.configure(text="展開查詢條件" if hide else "收合查詢條件")
            panes.after_idle(lambda: panes.sashpos(0, max(58, panes.winfo_height() // 3)))

        toggle = ttk.Button(bar, text="收合查詢條件", command=toggle_filters)
        toggle.pack(side="left")
        ttk.Label(bar, text=kind + "彙整", font=("Microsoft JhengHei UI", 10, "bold")).pack(side="left", padx=10)
        ttk.Button(bar, text="匯出彙整 Excel", command=lambda: self._export_results(kind)).pack(side="right")
        ttk.Label(bar, textvariable=info, wraplength=420).pack(side="left")
        cols = ("查詢名稱", "機關名稱", "案號", "標案名稱", "公告日期", "截止日", "預算金額")
        view = ttk.Treeview(panel, columns=cols, show="headings", height=4)
        for col, width in zip(cols, (110, 180, 125, 310, 100, 100, 110)):
            view.heading(col, text=col)
            view.column(col, width=width, minwidth=60)
        scroll = ttk.Scrollbar(panel, command=view.yview)
        scroll.pack(side="right", fill="y")
        view.configure(yscrollcommand=scroll.set)
        view.pack(fill="both", expand=True)
        self.results[kind] = (view, info)
        self.pages[kind] = {}
        self.result_panels[kind] = (panes, panel, toggle)

    def _show_results(self, kind):
        panes, panel, toggle = self.result_panels[kind]
        if str(panel) not in panes.panes():
            panes.add(panel, weight=2)
            toggle.invoke()

    def _query_table(self, parent, start):
        actions = ttk.Frame(parent)
        actions.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(12, 8))
        panes = ttk.Panedwindow(parent, orient=tk.VERTICAL)
        panes.grid(row=4, column=0, columnspan=2, sticky="nsew")
        frame = ttk.Frame(panes)
        panes.add(frame, weight=1)
        self._build_results(parent, panes, "招標" if parent is self.query_tab else "公開徵求")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        columns = ("序號", "查詢名稱", "查詢類型", "日期條件", "起日", "迄日", "開啟狀態")
        tree = ttk.Treeview(frame, columns=columns, displaycolumns=columns[:-1],
                            show="tree headings", selectmode="extended")
        tree.heading("#0", text="內建瀏覽器")
        tree.column("#0", width=122, stretch=False)
        for col, width in zip(columns, (56, 240, 130, 115, 120, 120, 105)):
            tree.heading(col, text=col)
            tree.column(col, width=width, stretch=col == "查詢名稱",
                        anchor="w" if col == "查詢名稱" else "center")
        tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=scroll.set)
        self.queries[tree] = {}
        ttk.Button(actions, text="開始查詢", style="Primary.TButton", command=start).pack(side=tk.LEFT)
        browser = ttk.Combobox(actions, values=("內建瀏覽器", "系統預設瀏覽器"),
                               state="readonly", width=15)
        browser.current(0)
        browser.pack(side=tk.LEFT, padx=(14, 0))

        def open_pages(all_rows=False):
            if browser.current() == 0:
                self._embedded(tree, all_rows=all_rows)
            elif all_rows:
                self._open_all_queries(tree)
            else:
                self._open_query(tree)

        ttk.Button(actions, text="開啟選取", command=open_pages).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(actions, text="全部開啟", command=lambda: open_pages(True)).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(actions, text="清除清單", command=lambda: self._clear_queries(tree)).pack(side=tk.RIGHT)
        return tree

    def _clear_queries(self, tree):
        tree.delete(*tree.get_children())
        self.queries[tree].clear()
        self.status_var.set("準備就緒")

    def _populate(self, tree, keywords, kind, condition, dates, endpoint, params):
        self._clear_queries(tree)
        for index, word in enumerate(keywords, 1):
            url = f"{endpoint}?{urlencode(params(word))}"
            values = (index, word, kind, condition, *dates)
            item = tree.insert("", "end", values=values)
            self._set_query_state(tree, item, "未開啟")
            self.queries[tree][item] = (values, url)
        self._embedded(tree, all_rows=True)

    def _set_query_state(self, tree, item, state):
        tree.set(item, "開啟狀態", state)
        tree.item(item, text=state, image=self.status_icons[state])

    def _open_query(self, tree):
        selection = tree.selection()
        if not selection:
            messagebox.showinfo("請選取查詢", "請先建立清單並選取至少一筆查詢。")
            return
        self._open_items(tree, selection)

    def _open_all_queries(self, tree):
        items = tree.get_children()
        if not items:
            messagebox.showinfo("沒有資料", "請先按「開始查詢」建立清單。")
            return
        self._open_items(tree, items)

    def _open_items(self, tree, items):
        failures = []
        for item in items:
            values, url = self.queries[tree][item]
            try:
                opened = webbrowser.open_new_tab(url)
            except (webbrowser.Error, OSError):
                opened = False
            if not opened:
                failures.append(values[1])
        if failures:
            messagebox.showwarning("開啟失敗", "無法開啟的查詢：" + "、".join(failures))

    def _launch_browser(self, manifest):
        # The packaged launcher executable cannot run Python scripts itself.
        python = Path(sys.executable)
        if getattr(sys, "frozen", False):
            python = python.parent / "python" / "python.exe"
            if not python.is_file():
                raise OSError(f"找不到整合包的 Python：{python}")

        host = tk.Frame(self, bg="#f5f7fa")
        self.browser_host = host
        host.place(x=0, y=0, relwidth=1, relheight=1)
        host.lift()
        tk.Label(host, text="正在載入內建瀏覽器…", bg="#f5f7fa").place(
            relx=0.5, rely=0.5, anchor="center")
        host.update_idletasks()
        # Embedded Python's ._pth may omit the tool and its local packages.
        bootstrap = ("import sys,runpy; sys.argv.pop(0); "
                     "sys.path.insert(0,sys.argv.pop(0)); "
                     "runpy.run_path(sys.argv[0],run_name='__main__')")
        cmd = [str(python), "-c", bootstrap, str(APP_DIR), str(APP_DIR / "result_window.py"),
               str(manifest), str(host.winfo_id())]
        try:
            return subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            self._hide_browser()
            raise

    def _hide_browser(self):
        if self.browser_host is not None:
            self.browser_host.destroy()
            self.browser_host = None

    def _embedded(self, tree, all_rows=False):
        if self.browser_host is not None:
            return
        items = tree.get_children() if all_rows else tree.selection()
        if not items:
            messagebox.showinfo("請選取查詢", "請先選取一筆或多筆查詢。")
            return
        kind = "招標" if tree is self.tree else "公開徵求"
        batch = self.output_dir / kind / uuid4().hex
        entries = []
        try:
            for index, item in enumerate(items):
                values, url = self.queries[tree][item]
                folder = batch / str(index)
                folder.mkdir(parents=True)
                entries.append({"name": values[1], "url": url, "folder": str(folder)})
            manifest = batch / "queries.json"
            manifest.write_text(json.dumps({"kind": kind, "entries": entries}, ensure_ascii=False), encoding="utf8")
            proc = self._launch_browser(manifest)
        except OSError as exc:
            messagebox.showerror("無法開啟內建瀏覽器", str(exc))
            return
        for item, entry in zip(items, entries):
            self.windows[Path(entry["folder"])] = (proc, tree, item, kind, entry["name"])
            self._set_query_state(tree, item, "開啟中")
        self.status_var.set(f"共 {len(items)} 個分頁，全部載入後請按「儲存全部」。")

    def _poll_saved(self):
        try:
            for folder, (proc, tree, item, kind, keyword) in list(self.windows.items()):
                code = proc.poll()
                for marker in folder.glob("*.ready"):
                    try:
                        rows = saved_results.read_page(marker.with_suffix(".html"), keyword, kind == "公開徵求")
                    except (ValueError, OSError) as exc:
                        self._show_results(kind)
                        self.results[kind][1].set(str(exc))
                        self.status_var.set(str(exc))
                    else:
                        self.pages[kind][marker] = rows
                        self.dirty.add(kind)
                    marker.unlink(missing_ok=True)
                if code is not None:
                    del self.windows[folder]
                    if tree.exists(item) and not any(w[1:3] == (tree, item) for w in self.windows.values()):
                        self._set_query_state(tree, item, "開啟失敗" if code else "已關閉")
            if self.browser_host is not None and not self.windows:
                self._hide_browser()
                if code:
                    messagebox.showerror("瀏覽器啟動或執行失敗", "內建瀏覽器已結束，請確認整合包已安裝 PySide6。")
            for kind in list(self.dirty):
                rows = saved_results.merge(self.pages[kind].values())
                view, info = self.results[kind]
                view.delete(*view.get_children())
                for row in rows:
                    view.insert("", "end", values=tuple(row.get(k, "") for k in (
                        "query_keyword", "agency", "tender_id", "tender_name", "announcement_date",
                        "deadline" if kind == "公開徵求" else "bid_deadline", "budget_amount")))
                self.merged_rows[kind] = rows
                self._show_results(kind)
                info.set(f"本次啟動累計 {len(self.pages[kind])} 頁，去重後 {len(rows)} 筆。關閉程式會清除暫存，請先匯出 Excel 保存。")
                self.status_var.set(info.get())
                self.dirty.remove(kind)
        except Exception as exc:
            self.status_var.set(f"整理失敗：{exc}")
        finally:
            self.poll_job = self.after(500 if self.windows else 1000, self._poll_saved)

    def _export_results(self, kind):
        rows = self.merged_rows.get(kind)
        if not rows:
            messagebox.showinfo("沒有資料", "請先在內建瀏覽器儲存查詢結果。")
            return
        path = filedialog.asksaveasfilename(
            title=f"匯出{kind}彙整", defaultextension=".xlsx",
            filetypes=[("Excel", "*.xlsx")],
            initialfile=f"{kind}彙整_{datetime.now():%Y%m%d_%H%M%S}.xlsx",
        )
        if not path:
            return
        try:
            saved_results.export(rows, Path(path))
        except Exception as exc:
            messagebox.showerror("匯出失敗", str(exc))
            return
        self.status_var.set(f"已匯出 {len(rows)} 筆至 {path}")

    def _build_appeal_tab(self) -> None:
        self.appeal_tab.columnconfigure(0, weight=1)
        self.appeal_tab.columnconfigure(1, weight=1)
        self.appeal_tab.rowconfigure(4, weight=1)

        category_box = ttk.Frame(self.appeal_tab)
        category_box.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        category_box.columnconfigure(0, weight=1)
        ttk.Label(category_box, text="選分類（可多選，再從右側挑選標案名稱）").grid(row=0, column=0, sticky="w")
        category_frame = ttk.Frame(category_box)
        category_frame.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        category_frame.columnconfigure(0, weight=1)
        self.appeal_category_listbox = tk.Listbox(
            category_frame,
            height=6,
            selectmode=tk.EXTENDED,
            exportselection=False,
            font=("Microsoft JhengHei UI", 10),
        )
        self.appeal_category_listbox.grid(row=0, column=0, sticky="nsew")
        self.appeal_category_listbox.bind("<<ListboxSelect>>", lambda _event: self._refresh_appeal_keyword_listbox())
        self.appeal_category_listbox.bind(
            "<Button-1>",
            lambda event: self._toggle_category_selection(self.appeal_category_listbox, event, self._refresh_appeal_keyword_listbox),
        )
        category_scroll = ttk.Scrollbar(category_frame, orient="vertical", command=self.appeal_category_listbox.yview)
        category_scroll.grid(row=0, column=1, sticky="ns")
        self.appeal_category_listbox.configure(yscrollcommand=category_scroll.set)
        category_actions = ttk.Frame(category_box)
        category_actions.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        ttk.Button(category_actions, text="全選分類", command=self.select_all_appeal_categories).pack(side=tk.LEFT)
        ttk.Button(category_actions, text="取消分類", command=self.clear_appeal_category_selection).pack(side=tk.LEFT, padx=(6, 0))

        keyword_box = ttk.Frame(self.appeal_tab)
        keyword_box.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        keyword_box.columnconfigure(0, weight=1)
        ttk.Label(keyword_box, text="標案名稱（點選可多選，再點一次取消）").grid(row=0, column=0, sticky="w")
        keyword_frame = ttk.Frame(keyword_box)
        keyword_frame.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        keyword_frame.columnconfigure(0, weight=1)
        self.appeal_keyword_listbox = tk.Listbox(
            keyword_frame,
            height=6,
            selectmode=tk.MULTIPLE,
            exportselection=False,
            font=("Microsoft JhengHei UI", 10),
        )
        self.appeal_keyword_listbox.grid(row=0, column=0, sticky="nsew")
        keyword_scroll = ttk.Scrollbar(keyword_frame, orient="vertical", command=self.appeal_keyword_listbox.yview)
        keyword_scroll.grid(row=0, column=1, sticky="ns")
        self.appeal_keyword_listbox.configure(yscrollcommand=keyword_scroll.set)
        ttk.Label(
            keyword_box,
            text="未點選名稱時查整個分類，另加下方臨時名稱。按「開始查詢」會用內建瀏覽器開啟全部查詢。下拉選單只適用於重新開啟頁面。",
            foreground="#666",
            wraplength=520,
        ).grid(row=2, column=0, sticky="ew", pady=(6, 0))

        manual_box = ttk.Frame(self.appeal_tab)
        manual_box.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        manual_box.columnconfigure(0, weight=1)
        ttk.Label(manual_box, text="臨時標案名稱（一行一個，不會存入 JSON）").grid(row=0, column=0, sticky="w")
        self.appeal_keyword_text = tk.Text(manual_box, height=3, wrap="word", font=("Microsoft JhengHei UI", 10))
        self.appeal_keyword_text.grid(row=1, column=0, sticky="ew", pady=(4, 0))

        date_row = ttk.LabelFrame(self.appeal_tab, text="公開徵求日期（起訖）", padding=10)
        date_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        default_start, default_end = self._recent_appeal_range()
        ttk.Label(date_row, text="起日").pack(side=tk.LEFT, padx=(0, 4))
        self.appeal_start_date_var = tk.StringVar(value=default_start)
        ttk.Entry(date_row, width=14, textvariable=self.appeal_start_date_var).pack(side=tk.LEFT)
        ttk.Label(date_row, text="迄日").pack(side=tk.LEFT, padx=(10, 4))
        self.appeal_end_date_var = tk.StringVar(value=default_end)
        ttk.Entry(date_row, width=14, textvariable=self.appeal_end_date_var).pack(side=tk.LEFT)
        ttk.Button(date_row, text="最近 3 天", command=self.apply_recent_appeal_dates).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Label(date_row, text="日期用西元，例如 2026/07/09；民國年也可；區間請勿超過 3 個月",
                  foreground="#666").pack(side=tk.LEFT, padx=(10, 0))

        self.appeal_tree = self._query_table(self.appeal_tab, self.start_appeal_search)
        self._refresh_category_listboxes()

    def _recent_appeal_range(self) -> tuple[str, str]:
        today = datetime.now()
        start = today - timedelta(days=2)
        return start.strftime("%Y/%m/%d"), today.strftime("%Y/%m/%d")

    def apply_recent_appeal_dates(self) -> None:
        start, end = self._recent_appeal_range()
        self.appeal_start_date_var.set(start)
        self.appeal_end_date_var.set(end)

    def _selected_appeal_categories(self) -> list[str]:
        return [
            self.appeal_category_listbox.get(index)
            for index in self.appeal_category_listbox.curselection()
        ]

    def _refresh_appeal_keyword_listbox(self) -> None:
        if not hasattr(self, "appeal_keyword_listbox"):
            return
        self.appeal_keyword_listbox.delete(0, tk.END)
        # 只有選取分類才帶出該分類的標案名稱；沒選分類就清空
        keywords: list[str] = []
        for category in self._selected_appeal_categories():
            keywords.extend(self.saved_categories.get(category, []))
        for keyword in self._unique_keywords(keywords):
            self.appeal_keyword_listbox.insert(tk.END, keyword)

    def select_all_appeal_categories(self) -> None:
        self.appeal_category_listbox.selection_set(0, tk.END)
        self._refresh_appeal_keyword_listbox()

    def clear_appeal_category_selection(self) -> None:
        self.appeal_category_listbox.selection_clear(0, tk.END)
        self.appeal_keyword_listbox.selection_clear(0, tk.END)
        self._refresh_appeal_keyword_listbox()

    def _appeal_keywords(self) -> list[str]:
        box = self.appeal_keyword_listbox
        selected = [box.get(i) for i in box.curselection()] or list(box.get(0, tk.END))
        manual = self.appeal_keyword_text.get("1.0", "end").splitlines()
        return self._unique_keywords([*selected, *manual])

    def _appeal_inputs(self) -> tuple[list[str], str, str] | None:
        start_date = self.appeal_start_date_var.get().strip()
        end_date = self.appeal_end_date_var.get().strip()
        if not start_date or not end_date:
            messagebox.showwarning("缺少日期", "請輸入公開徵求日期的起日與迄日。")
            return
        try:
            start_norm = tender_search.normalize_roc_date(start_date)
            end_norm = tender_search.normalize_roc_date(end_date)
            start_dt = datetime.strptime(start_norm, "%Y/%m/%d")
            end_dt = datetime.strptime(end_norm, "%Y/%m/%d")
        except ValueError as exc:
            messagebox.showwarning("日期格式錯誤", str(exc))
            return
        if end_dt < start_dt:
            messagebox.showwarning("日期顛倒", "迄日不可早於起日。")
            return
        if (end_dt - start_dt).days > 93:
            messagebox.showwarning("區間過長", "公開徵求查詢的日期區間請勿超過 3 個月，請縮短後再查。")
            return

        keywords = self._appeal_keywords()
        if not keywords:
            messagebox.showwarning("缺少查詢條件", "請先選取分類，或輸入臨時標案名稱後再查詢。")
            return

        return keywords, start_norm, end_norm

    def start_appeal_search(self) -> None:
        inputs = self._appeal_inputs()
        if inputs:
            keywords, start, end = inputs
            self._populate(self.appeal_tree, keywords, "公開徵求查詢", "日期區間", (start, end),
                           tender_search.APPEAL_URL,
                           lambda word: tender_search.build_appeal_params(word, start, end))


def main() -> None:
    root = tk.Tk()
    root.title("標案批次查詢")
    root.geometry("1220x760")
    root.minsize(960, 560)
    app = TenderNoticeApp(root)
    app.pack(fill="both", expand=True)
    root.mainloop()


if __name__ == "__main__":
    main()
