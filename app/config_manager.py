import os
import sys
import json
import uuid
from typing import Optional
from datetime import datetime


class ConfigManager:
    _instance: Optional['ConfigManager'] = None

    def __init__(self):
        self._config_dir = self._get_config_dir()
        self._config_path = os.path.join(self._config_dir, 'screen_point_tool_config.json')
        self._data: dict = {}
        self._load()

    @staticmethod
    def _get_config_dir() -> str:
        if getattr(sys, 'frozen', False):
            return os.path.dirname(sys.executable)

        cwd = os.getcwd()
        if os.path.exists(os.path.join(cwd, 'main.py')):
            return cwd

        if len(sys.argv) > 0:
            entry_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
            if os.path.exists(os.path.join(entry_dir, 'main.py')):
                return entry_dir

        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    @staticmethod
    def get_instance() -> 'ConfigManager':
        if ConfigManager._instance is None:
            ConfigManager._instance = ConfigManager()
        return ConfigManager._instance

    CURRENT_VERSION = '1.8'

    def _load(self) -> None:
        if os.path.exists(self._config_path):
            try:
                with open(self._config_path, 'r', encoding='utf-8') as f:
                    self._data = json.load(f)
            except (json.JSONDecodeError, IOError):
                self._data = self._get_default_config()
        else:
            self._data = self._get_default_config()
        # Sync version to current
        if self._data.get('app_version') != self.CURRENT_VERSION:
            self._migrate(self._data.get('app_version'))
            self._data['app_version'] = self.CURRENT_VERSION
            self.save()
        self._ensure_default_group()

    def _migrate(self, old_version) -> None:
        """版本迁移。1.3：报名连点取样框默认从 150x44 收紧为 110x30
        （旧默认约为实际按钮的两倍大）。只迁移仍等于旧默认的配置，
        用户手动改过的不动。1.4：宣战连点改为 OCR 判定 + 回车确认，
        补齐新参数（旧配置缺这些键，运行时按默认值工作）。1.8：宣战连点改为
        两阶段（先在入口点位预连点），取样框不再在启动时自适应，roi_auto 作废。"""
        sc = (self._data.get('settings') or {}).get('signup_clicker') or {}
        if sc.get('roi_w') == 150 and sc.get('roi_h') == 44:
            sc['roi_w'], sc['roi_h'] = 110, 30

        dc = (self._data.get('settings') or {}).get('declare_clicker')
        if isinstance(dc, dict):
            # 1.6：检测带尺寸改为按屏幕比例（0.52 x 0.42），旧默认 1000x420 换算过去，
            # 这样换到 2K/4K/高缩放机器上不用再手调；手工改过的像素值保持原样。
            if dc.get('band_w') == 1000 and dc.get('band_h') == 420:
                dc['band_w'], dc['band_h'] = 0.52, 0.42
            dc.pop('roi_auto', None)
            defaults = self._get_default_config()['settings']['declare_clicker']
            for k, v in defaults.items():
                dc.setdefault(k, v)

    def _get_default_config(self) -> dict:
        default_group_id = str(uuid.uuid4())
        return {
            'app_version': '1.3',
            'groups': [
                {
                    'id': default_group_id,
                    'name': '默认分组',
                    'order': 0
                }
            ],
            'points': [],
            'settings': {
                'window_topmost': True,
                'theme': 'dark',
                'window_x': None,
                'window_y': None,
                'shortcuts': {
                    'toggle_tracker': 'F6',
                    'collect_point': 'Ctrl+Shift+C, 鼠标左键',
                    'toggle_menu': 'F7'
                },
                'point_style': {
                    'type': 'scope',
                    'size': 10,
                    'color': '#1de22c',
                    'line_width': 2,
                    'alpha': 1.0
                },
                'auto_click': {
                    'start_key': 'F8',
                    'stop_key': 'F9',
                    'interval': 100
                },
                'signup_clicker': {
                    'start_key': 'F10',
                    'interval': 100,
                    'similarity': 0.75,
                    'roi_w': 110,
                    'roi_h': 30,
                    'roi_auto': True,
                    'ocr_judge': True,
                    'ocr_recheck': True,
                    'ocr_success': ['取消报名'],
                    'ocr_veto': ['取消'],
                    'ocr_target': ['报名'],
                    'ocr_rearm_max': 3
                },
                'declare_clicker': {
                    'start_key': 'Ctrl+F11',
                    'interval': 100,
                    'similarity': 0.75,
                    'min_blocks': 15,
                    'band_w': 0.52,
                    'band_h': 0.42,
                    'roi_w': 150,
                    'roi_h': 44,
                    'ocr_judge': True,
                    'ocr_target': ['确认宣战', '宣战'],
                    'ocr_success': ['取消宣战', '已宣战', '宣战成功'],
                    'ocr_veto': ['取消'],
                    'ocr_dialog': ['是否要确认宣战', '是否确认宣战',
                                   '是否要确认', '是否确认'],
                    'dialog_probe_ms': 1200,
                    'dialog_miss_limit': 3,
                    'enter_retry': 3,
                    'confirm_wait_ms': 450
                }
            }
        }

    def _ensure_default_group(self) -> None:
        if not self._data.get('groups'):
            self._data['groups'] = self._get_default_config()['groups']
            self.save()

    def save(self) -> None:
        try:
            with open(self._config_path, 'w', encoding='utf-8') as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
        except IOError as e:
            print(f'[ConfigManager] 保存失败: {e}')

    def get_groups(self) -> list:
        return self._data.get('groups', [])

    def add_group(self, name: str) -> dict:
        group_id = str(uuid.uuid4())
        order = len(self._data.get('groups', []))
        group = {
            'id': group_id,
            'name': name,
            'order': order
        }
        self._data.setdefault('groups', []).append(group)
        self.save()
        return group

    def delete_group(self, group_id: str) -> None:
        self._data['groups'] = [g for g in self._data.get('groups', []) if g['id'] != group_id]
        self._data['points'] = [p for p in self._data.get('points', []) if p.get('group_id') != group_id]
        self.save()

    def rename_group(self, group_id: str, new_name: str) -> None:
        for group in self._data.get('groups', []):
            if group['id'] == group_id:
                group['name'] = new_name
                break
        self.save()

    def get_points(self, group_id: Optional[str] = None) -> list:
        points = self._data.get('points', [])
        if group_id:
            return [p for p in points if p.get('group_id') == group_id]
        return points

    def add_point(self, name: str, x: int, y: int, screen_index: int,
                  screen_name: str, screen_width: int, screen_height: int,
                  group_id: Optional[str] = None) -> dict:
        if not group_id:
            groups = self._data.get('groups', [])
            group_id = groups[0]['id'] if groups else None

        point_id = str(uuid.uuid4())
        x_percent = round(x / screen_width, 4) if screen_width > 0 else 0
        y_percent = round(y / screen_height, 4) if screen_height > 0 else 0

        point = {
            'id': point_id,
            'name': name,
            'group_id': group_id,
            'x': x,
            'y': y,
            'x_percent': x_percent,
            'y_percent': y_percent,
            'screen_index': screen_index,
            'screen_name': screen_name,
            'screen_width': screen_width,
            'screen_height': screen_height,
            'visible': True,
            'label_offset_x': 0,
            'label_offset_y': 0,
            'created_at': datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
        }
        self._data.setdefault('points', []).append(point)
        self.save()
        return point

    def update_point(self, point_id: str, updates: dict) -> None:
        for point in self._data.get('points', []):
            if point['id'] == point_id:
                point.update(updates)
                break
        self.save()

    def delete_point(self, point_id: str) -> None:
        self._data['points'] = [p for p in self._data.get('points', []) if p['id'] != point_id]
        self.save()

    def get_settings(self) -> dict:
        return self._data.get('settings', {})

    def update_settings(self, updates: dict) -> None:
        self._data.setdefault('settings', {}).update(updates)
        self.save()

    def get_default_group_id(self) -> Optional[str]:
        groups = self._data.get('groups', [])
        return groups[0]['id'] if groups else None

    def get_version(self) -> str:
        return self._data.get('app_version', self.CURRENT_VERSION)
