import tkinter as tk
from tkinter import ttk, simpledialog, messagebox

from .utils import move_mouse


class BookmarkManager:
    def __init__(self, master, config_manager, on_goto=None, on_toggle_visible=None,
                 on_delete=None, on_rename_group=None, on_add_group=None,
                 on_delete_group=None, on_group_changed=None):
        self.master = master
        self.cfg = config_manager
        self.on_goto = on_goto
        self.on_toggle_visible = on_toggle_visible
        self.on_delete = on_delete
        self.on_rename_group = on_rename_group
        self.on_add_group = on_add_group
        self.on_delete_group = on_delete_group
        self.on_group_changed = on_group_changed

        self._group_id_map: dict = {}

    def build_ui(self, parent):
        self.container = tk.Frame(parent, bg='#16162a')

        top_frame = tk.Frame(self.container, bg='#16162a')
        top_frame.pack(fill=tk.X, padx=6, pady=(4, 0))

        self.group_var = tk.StringVar()
        self.group_combo = ttk.Combobox(
            top_frame, textvariable=self.group_var,
            state='readonly', width=14
        )
        self.group_combo.pack(side=tk.LEFT)
        self.group_combo.bind('<<ComboboxSelected>>', self._on_group_select)

        self.group_menu_btn = tk.Label(
            top_frame, text='☰', bg='#16162a', fg='#a0a0b8',
            font=('Arial', 10), cursor='hand2'
        )
        self.group_menu_btn.pack(side=tk.LEFT, padx=(4, 0))
        self.group_menu_btn.bind('<Button-1>', self._show_group_menu)

        add_group_btn = tk.Label(
            top_frame, text='+', bg='#16162a', fg='#1de22c',
            font=('Arial', 12), cursor='hand2'
        )
        add_group_btn.pack(side=tk.LEFT, padx=(4, 4))
        add_group_btn.bind('<Button-1>', lambda e: self._add_group())

        canvas_frame = tk.Frame(self.container, bg='#16162a')
        canvas_frame.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)

        self.canvas = tk.Canvas(canvas_frame, bg='#16162a', highlightthickness=0)
        self.scrollbar = ttk.Scrollbar(canvas_frame, orient='vertical', command=self.canvas.yview)
        self.scroll_frame = tk.Frame(self.canvas, bg='#16162a')

        self.canvas.create_window((0, 0), window=self.scroll_frame, anchor='nw', tags='inner')
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.scroll_frame.bind('<Configure>', self._on_frame_configure)
        self.canvas.bind('<Configure>', self._on_canvas_configure)
        self.canvas.bind_all('<MouseWheel>', self._on_mousewheel)

    def _on_frame_configure(self, event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox('all'))

    def _on_canvas_configure(self, event):
        self.canvas.itemconfig('inner', width=event.width)

    def _on_mousewheel(self, event):
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), 'units')

    def _show_group_menu(self, event):
        menu = tk.Menu(self.master, tearoff=0, bg='#1e1e3a', fg='#e8e8f0',
                       activebackground='#3a3a68', activeforeground='#e8e8f0')
        menu.add_command(label='重命名分组', command=self._rename_group)
        menu.add_command(label='删除分组', command=self._delete_group)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _add_group(self):
        name = simpledialog.askstring('新建分组', '请输入分组名称：', parent=self.container)
        if name and name.strip():
            group = self.cfg.add_group(name.strip())
            self._reload_groups()
            self.group_var.set(group['name'])
            self._on_group_select()
            if self.on_add_group:
                self.on_add_group(group)

    def _rename_group(self):
        name = self.group_var.get()
        if not name:
            return
        gid = self._group_id_map.get(name)
        if not gid:
            return
        group = self._get_group_by_id(gid)
        if not group:
            return
        new_name = simpledialog.askstring(
            '重命名分组', '请输入新名称：',
            initialvalue=group['name'], parent=self.container
        )
        if new_name and new_name.strip():
            self.cfg.rename_group(gid, new_name.strip())
            self._reload_groups()
            self.group_var.set(new_name.strip())
            self._on_group_select()
            if self.on_rename_group:
                self.on_rename_group(gid, new_name.strip())

    def _delete_group(self):
        name = self.group_var.get()
        if not name:
            return
        gid = self._group_id_map.get(name)
        if not gid:
            return
        group = self._get_group_by_id(gid)
        if not group:
            return
        if messagebox.askyesno(
            '删除分组',
            f'确定要删除分组 "{group["name"]}" 吗？\n组内点位也将被删除。',
            parent=self.container
        ):
            self.cfg.delete_group(gid)
            self._reload_groups()
            if self.on_delete_group:
                self.on_delete_group(gid)
            self._on_group_select()

    def _get_group_by_id(self, gid):
        for g in self.cfg.get_groups():
            if g['id'] == gid:
                return g
        return None

    def _reload_groups(self):
        groups = self.cfg.get_groups()
        values = ['全部'] + [g['name'] for g in groups]
        self.group_combo['values'] = values
        self._group_id_map = {g['name']: g['id'] for g in groups}
        if groups:
            current = self.group_var.get()
            if not current or current not in values:
                self.group_var.set('全部')

    def _get_selected_group_id(self):
        name = self.group_var.get()
        if name == '全部':
            return None
        return self._group_id_map.get(name)

    def _on_group_select(self, event=None):
        gid = self._get_selected_group_id()
        self.refresh()
        if self.on_group_changed:
            self.on_group_changed(gid)

    def show(self):
        self.container.pack(fill=tk.BOTH, expand=True)
        self.container.lift()
        self._reload_groups()
        self.refresh()

    def hide(self):
        self.container.pack_forget()

    def toggle(self):
        if self.container.winfo_ismapped():
            self.hide()
        else:
            self.show()

    def is_visible(self):
        return self.container.winfo_ismapped()

    def compute_needed_height(self) -> int:
        gid = self._get_selected_group_id()
        points = self.cfg.get_points(gid)
        count = max(1, len(points))
        top_bar = 35
        row_height = 38
        padding = 16
        return top_bar + count * row_height + padding

    def _get_fallback_group_id(self):
        groups = self.cfg.get_groups()
        if groups:
            return groups[0]['id']
        return None

    def refresh(self):
        for widget in self.scroll_frame.winfo_children():
            widget.destroy()

        gid = self._get_selected_group_id()
        if gid is None:
            groups = self.cfg.get_groups()
            if not groups:
                empty = tk.Label(
                    self.scroll_frame, text='请先创建分组',
                    bg='#16162a', fg='#a0a0b8',
                    font=('Microsoft YaHei', 10)
                )
                empty.pack(pady=20)
                return
            points = self.cfg.get_points()
        else:
            points = self.cfg.get_points(gid)

        if not points:
            empty = tk.Label(
                self.scroll_frame, text='暂无收藏点',
                bg='#16162a', fg='#a0a0b8',
                font=('Microsoft YaHei', 10)
            )
            empty.pack(pady=20)
            return

        for pt in points:
            self._create_point_row(pt)

    def highlight_point(self, point_id):
        for widget in self.scroll_frame.winfo_children():
            if isinstance(widget, tk.Frame) and hasattr(widget, 'point_id'):
                if widget.point_id == point_id:
                    widget.config(bg='#3a3a68')
                    for child in widget.winfo_children():
                        child.config(bg='#3a3a68')
                        for sub in child.winfo_children():
                            sub.config(bg='#3a3a68')
                else:
                    widget.config(bg='#252545')
                    for child in widget.winfo_children():
                        child.config(bg='#252545')
                        for sub in child.winfo_children():
                            sub.config(bg='#252545')

    def unhighlight_point(self):
        for widget in self.scroll_frame.winfo_children():
            if isinstance(widget, tk.Frame) and hasattr(widget, 'point_id'):
                widget.config(bg='#252545')
                for child in widget.winfo_children():
                    child.config(bg='#252545')
                    for sub in child.winfo_children():
                        sub.config(bg='#252545')

    def _create_point_row(self, pt):
        row = tk.Frame(self.scroll_frame, bg='#252545', height=36)
        row.point_id = pt['id']
        row.pack(fill=tk.X, pady=(0, 2))
        row.pack_propagate(False)

        name_lbl = tk.Label(
            row, text=pt['name'], bg='#252545', fg='#e8e8f0',
            font=('Microsoft YaHei', 9), anchor='w',
            cursor='hand2'
        )
        name_lbl.pack(side=tk.LEFT, fill=tk.Y, padx=(6, 4))
        name_lbl.bind(
            '<Enter>',
            lambda e, p=pt: name_lbl.config(
                text=f"{p['name']}  ({p['x']}, {p['y']}) [{p.get('screen_index', 0)}]"
            )
        )
        name_lbl.bind('<Leave>', lambda e, p=pt: name_lbl.config(text=p['name']))

        btn_frame = tk.Frame(row, bg='#252545')
        btn_frame.pack(side=tk.RIGHT, padx=4)

        goto_btn = tk.Label(
            btn_frame, text='↗', bg='#252545', fg='#1de22c',
            font=('Arial', 11), cursor='hand2'
        )
        goto_btn.pack(side=tk.LEFT, padx=2)
        goto_btn.bind('<Button-1>', lambda e, p=pt: self._goto_point(p))

        eye = '👁' if pt.get('visible', True) else '🚫'
        eye_btn = tk.Label(
            btn_frame, text=eye, bg='#252545', fg='#a0a0b8',
            font=('Arial', 9), cursor='hand2'
        )
        eye_btn.pack(side=tk.LEFT, padx=2)
        eye_btn.bind('<Button-1>', lambda e, p=pt, b=eye_btn: self._toggle_visible(p, b))

        move_btn = tk.Label(
            btn_frame, text='⎘', bg='#252545', fg='#1de22c',
            font=('Arial', 9), cursor='hand2'
        )
        move_btn.pack(side=tk.LEFT, padx=2)
        move_btn.bind('<Button-1>', lambda e, p=pt: self._move_point_to_group(p))

        del_btn = tk.Label(
            btn_frame, text='🗑', bg='#252545', fg='#ff4757',
            font=('Arial', 9), cursor='hand2'
        )
        del_btn.pack(side=tk.LEFT, padx=2)
        del_btn.bind('<Button-1>', lambda e, p=pt: self._delete_point(p))

    def _goto_point(self, pt):
        move_mouse(pt['x'], pt['y'])
        if self.on_goto:
            self.on_goto(pt['id'])

    def _toggle_visible(self, pt, btn):
        new_val = not pt.get('visible', True)
        self.cfg.update_point(pt['id'], {'visible': new_val})
        pt['visible'] = new_val
        btn.config(text='👁' if new_val else '🚫')
        if self.on_toggle_visible:
            self.on_toggle_visible(pt['id'], new_val)

    def _move_point_to_group(self, pt):
        groups = self.cfg.get_groups()
        if len(groups) <= 1:
            messagebox.showinfo('提示', '当前只有一个分组，无法移动', parent=self.container)
            return
        current_gid = pt.get('group_id')
        choices = [g for g in groups if g['id'] != current_gid]
        if not choices:
            return

        menu = tk.Menu(self.master, tearoff=0, bg='#1e1e3a', fg='#e8e8f0',
                       activebackground='#3a3a68', activeforeground='#e8e8f0')
        for g in choices:
            menu.add_command(label=g['name'], command=lambda gid=g['id']: self._do_move_point(pt, gid))
        try:
            menu.tk_popup(self.master.winfo_pointerx(), self.master.winfo_pointery())
        finally:
            menu.grab_release()

    def _do_move_point(self, pt, new_gid):
        self.cfg.update_point(pt['id'], {'group_id': new_gid})
        pt['group_id'] = new_gid
        self.refresh()

    def _delete_point(self, pt):
        if messagebox.askyesno(
            '删除点位', f'确定要删除 "{pt["name"]}" 吗？',
            parent=self.container
        ):
            self.cfg.delete_point(pt['id'])
            if self.on_delete:
                self.on_delete(pt['id'])
            self.refresh()
