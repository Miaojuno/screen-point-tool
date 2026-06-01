import tkinter as tk


class PointLabel:
    def __init__(self, master, point_data, style=None, on_update=None):
        self.master = master
        self.point_data = point_data
        self.on_update = on_update
        self.style = style or {'type': 'cross', 'size': 10, 'color': '#1de22c', 'line_width': 2, 'alpha': 1.0}

        size = self.style.get('size', 10)
        color = self.style.get('color', '#1de22c')
        line_w = self.style.get('line_width', 2)
        alpha = self.style.get('alpha', 1.0)

        # Main point window
        self.root = tk.Toplevel(master)
        self.root.overrideredirect(True)
        self.root.attributes('-topmost', True)
        self.root.configure(bg='#000001')
        self.root.attributes('-transparentcolor', '#000001')
        self.root.attributes('-alpha', alpha)

        canvas_size = size * 2 + 4
        self.canvas = tk.Canvas(
            self.root,
            width=canvas_size,
            height=canvas_size,
            bg='#000001',
            highlightthickness=0
        )
        self.canvas.pack()

        cx = canvas_size // 2
        cy = canvas_size // 2
        half = size
        r = max(3, line_w)

        self.canvas.create_line(
            cx - half, cy, cx + half, cy,
            fill=color, width=line_w
        )
        self.canvas.create_line(
            cx, cy - half, cx, cy + half,
            fill=color, width=line_w
        )
        self.canvas.create_oval(
            cx - r, cy - r, cx + r, cy + r,
            fill=color, outline=color
        )

        # Hover hint window (hollow cross)
        self.hover_root = tk.Toplevel(master)
        self.hover_root.overrideredirect(True)
        self.hover_root.attributes('-topmost', True)
        self.hover_root.configure(bg='#000001')
        self.hover_root.attributes('-transparentcolor', '#000001')
        self.hover_root.attributes('-alpha', alpha)

        hover_size = max(40, size * 3)
        hover_canvas_size = hover_size * 2 + 4
        self.hover_canvas = tk.Canvas(
            self.hover_root,
            width=hover_canvas_size,
            height=hover_canvas_size,
            bg='#000001',
            highlightthickness=0
        )
        self.hover_canvas.pack()

        hcx = hover_canvas_size // 2
        hcy = hover_canvas_size // 2
        hhalf = hover_size
        hgap = size + 4

        self.hover_canvas.create_line(
            hcx - hhalf, hcy, hcx - hgap, hcy,
            fill=color, width=line_w
        )
        self.hover_canvas.create_line(
            hcx + hgap, hcy, hcx + hhalf, hcy,
            fill=color, width=line_w
        )
        self.hover_canvas.create_line(
            hcx, hcy - hhalf, hcx, hcy - hgap,
            fill=color, width=line_w
        )
        self.hover_canvas.create_line(
            hcx, hcy + hgap, hcx, hcy + hhalf,
            fill=color, width=line_w
        )

        self._update_position()
        self.root.withdraw()
        self.hover_root.withdraw()

    def _update_position(self):
        sx = self.point_data.get('x', 0)
        sy = self.point_data.get('y', 0)
        off_x = self.point_data.get('label_offset_x', 0)
        off_y = self.point_data.get('label_offset_y', 0)

        size = self.style.get('size', 10)
        offset = size + 2
        self.root.geometry(f'+{sx + off_x - offset}+{sy + off_y - offset}')

        hover_size = max(40, size * 3)
        hover_offset = hover_size + 2
        self.hover_root.geometry(f'+{sx + off_x - hover_offset}+{sy + off_y - hover_offset}')

    def show(self):
        self.root.deiconify()
        self.root.lift()

    def hide(self):
        self.root.withdraw()
        self.hover_root.withdraw()

    def show_hover(self):
        self.root.withdraw()
        self.hover_root.deiconify()
        self.hover_root.lift()

    def hide_hover(self):
        self.hover_root.withdraw()
        self.root.deiconify()
        self.root.lift()

    def is_visible(self) -> bool:
        return self.root.winfo_viewable() or self.hover_root.winfo_viewable()

    def destroy(self):
        self.root.destroy()
        self.hover_root.destroy()

    def flash(self):
        orig_color = self.style.get('color', '#1de22c')
        flash_color = '#ffffff'
        for item in self.canvas.find_all():
            self.canvas.itemconfig(item, fill=flash_color)
            try:
                self.canvas.itemconfig(item, outline=flash_color)
            except tk.TclError:
                pass
        self.root.after(200, lambda: self._restore_color(orig_color))

    def _restore_color(self, color):
        for item in self.canvas.find_all():
            self.canvas.itemconfig(item, fill=color)
            try:
                self.canvas.itemconfig(item, outline=color)
            except tk.TclError:
                pass
