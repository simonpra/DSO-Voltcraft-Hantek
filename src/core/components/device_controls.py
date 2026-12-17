"""Left-sidebar oscilloscope device, channel, timebase, and trigger controls."""

from __future__ import annotations

import threading
import tkinter as tk
from tkinter import ttk
from typing import Any

from src.core.plugin_base import SystemComponent
from src.gui.components import Button, Checkbox, Combobox, Frame, Label, LabelSlider, Spinbox
from src.gui.wifi_setup import show_wifi_setup_dialog
from src.utils.constants import (
    CAPTURE_MODES,
    COUPLING_MODES,
    DEFAULT_PARAMS,
    TIMEBASES,
    TRIGGER_EDGES,
    TRIGGER_MODES,
    VOLT_DIVS,
)

MODE_LABELS: dict[str, str] = {
    "wifi": "WiFi",
    "sim": "Simulator",
}
LABEL_TO_MODE: dict[str, str] = {v: k for k, v in MODE_LABELS.items()}


class DeviceControlsComponent(SystemComponent):
    """Oscilloscope control panel mounted in the ``left_sidebar`` zone."""

    def __init__(self) -> None:
        self.context: Any = None
        self._root: Frame | None = None
        self._connected: bool = False
        self._mode_var: tk.StringVar | None = None
        self._mode_combo: Combobox | None = None
        self._wifi_setup_btn: Button | None = None
        self._device_var: tk.StringVar | None = None
        self._device_combo: Combobox | None = None
        self._connect_btn: Button | None = None
        self._battery_val_lbl: Label | None = None
        self._on_battery_cb = self._handle_battery_updated
        self._timebase_var: tk.StringVar | None = None
        self._capture_mode_var: tk.StringVar | None = None
        self._trig_source_var: tk.StringVar | None = None
        self._trig_mode_var: tk.StringVar | None = None
        self._trig_edge_var: tk.StringVar | None = None
        self._trig_level_var: tk.DoubleVar | None = None
        self._trig_slider: LabelSlider | None = None
        self._trig_debounce_id: Any = None
        self._ch_vars: dict[str, dict[str, Any]] = {}

    def on_load(self, context: Any) -> None:
        """Initialize ``context.state['params']`` if absent."""
        self.context = context
        state = getattr(context, "state", None)
        if isinstance(state, dict) and "params" not in state:
            state["params"] = dict(DEFAULT_PARAMS)
        bus = getattr(context, "event_bus", None)
        if bus is not None:
            bus.subscribe("TRANSPORT_MODE_CHANGED", self._on_external_mode_changed)
            bus.subscribe("BATTERY_UPDATED", self._on_battery_cb)

    def get_ui(self, parent_widget: Any, zone: str) -> Any:
        """Build the control sidebar when ``zone == 'left_sidebar'``."""
        if zone != "left_sidebar":
            return None

        params = self._get_params()
        self._root = Frame(parent_widget)

        self._build_device_section(self._root)
        self._build_acquisition_section(self._root)
        self._build_channel_section(self._root, "ch1", "Channel 1 (Yellow)", params)
        self._build_channel_section(self._root, "ch2", "Channel 2 (Cyan)", params)
        self._build_timebase_section(self._root, params)
        self._build_trigger_section(self._root, params)

        self._sync_mode_ui()
        self._refresh_devices()
        state = getattr(self.context, "state", None)
        if isinstance(state, dict):
            self._update_battery_label(state.get("battery"))
        return self._root

    def on_unload(self, context: Any) -> None:
        """Clean up component references on shutdown."""
        bus = getattr(context, "event_bus", None)
        if bus is not None:
            bus.unsubscribe("TRANSPORT_MODE_CHANGED", self._on_external_mode_changed)
            bus.unsubscribe("BATTERY_UPDATED", self._on_battery_cb)
        self.context = None

    # ------------------------------------------------------------------
    # UI builders
    # ------------------------------------------------------------------

    def _build_device_section(self, parent: tk.Misc) -> None:
        box = ttk.LabelFrame(parent, text="Device", padding=6)
        box.pack(fill="x", pady=(0, 6))

        row_mode = Frame(box)
        row_mode.pack(fill="x", pady=(0, 4))
        Label(row_mode, text="Transport:").pack(side="left", padx=(0, 6))

        initial_mode = self._current_mode()
        self._mode_var = tk.StringVar(value=MODE_LABELS.get(initial_mode, "WiFi"))
        self._mode_combo = Combobox(
            row_mode,
            textvariable=self._mode_var,
            values=list(MODE_LABELS.values()),
            state="readonly",
            width=10,
        )
        self._mode_combo.pack(side="left", fill="x", expand=True)
        self._mode_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_mode_selected())

        row_dev = Frame(box)
        row_dev.pack(fill="x", pady=(0, 4))
        self._device_var = tk.StringVar(value="")
        self._device_combo = Combobox(row_dev, textvariable=self._device_var, state="readonly")
        self._device_combo.pack(side="left", fill="x", expand=True, padx=(0, 4))
        Button(row_dev, text="Refresh", width=7, command=self._refresh_devices).pack(side="right")

        row_btn = Frame(box)
        row_btn.pack(fill="x")
        self._connect_btn = Button(row_btn, text="Connect", command=self._toggle_connect)
        self._connect_btn.pack(side="left", fill="x", expand=True)

        self._wifi_setup_btn = Button(
            row_btn,
            text="WiFi Setup...",
            command=self._open_wifi_setup,
        )

        row_bat = Frame(box)
        row_bat.pack(fill="x", pady=(6, 0))
        Label(row_bat, text="Battery:").pack(side="left")
        self._battery_val_lbl = Label(row_bat, text="---", anchor="e")
        self._battery_val_lbl.pack(side="right")

    def _build_acquisition_section(self, parent: tk.Misc) -> None:
        box = ttk.LabelFrame(parent, text="Acquisition", padding=6)
        box.pack(fill="x", pady=(0, 6))

        row = Frame(box)
        row.pack(fill="x")
        for label, cmd in (
            ("Run", self._on_run),
            ("Stop", self._on_stop),
            ("Single", self._on_single),
        ):
            Button(row, text=label, command=cmd).pack(side="left", fill="x", expand=True, padx=2)

    def _build_channel_section(
        self,
        parent: tk.Misc,
        ch_key: str,
        title: str,
        params: dict[str, Any],
    ) -> None:
        box = ttk.LabelFrame(parent, text=title, padding=6)
        box.pack(fill="x", pady=(0, 6))

        enabled_var = tk.BooleanVar(value=bool(params.get(f"{ch_key}_enabled", True)))
        vdiv_var = tk.StringVar(value=str(params.get(f"{ch_key}_vdiv", "1V")))
        coupling_var = tk.StringVar(value=str(params.get(f"{ch_key}_coupling", "DC")))
        offset_var = tk.DoubleVar(value=float(params.get(f"{ch_key}_offset", 0.0)))

        self._ch_vars[ch_key] = {
            "enabled": enabled_var,
            "vdiv": vdiv_var,
            "coupling": coupling_var,
            "offset": offset_var,
        }

        top_row = Frame(box)
        top_row.pack(fill="x", pady=(0, 4))
        Checkbox(
            top_row,
            text="Enable",
            variable=enabled_var,
            command=self._commit_params,
        ).pack(side="left")

        vdiv_labels = [label for label, _ in VOLT_DIVS]
        vdiv_combo = Combobox(
            top_row,
            textvariable=vdiv_var,
            values=vdiv_labels,
            state="readonly",
            width=8,
        )
        vdiv_combo.pack(side="right")
        vdiv_combo.bind("<<ComboboxSelected>>", lambda _e: self._commit_params())
        Label(top_row, text="V/div:").pack(side="right", padx=(0, 4))

        bot_row = Frame(box)
        bot_row.pack(fill="x")
        Label(bot_row, text="Coupling:").pack(side="left")
        coup_combo = Combobox(
            bot_row,
            textvariable=coupling_var,
            values=COUPLING_MODES,
            state="readonly",
            width=6,
        )
        coup_combo.pack(side="left", padx=(4, 8))
        coup_combo.bind("<<ComboboxSelected>>", lambda _e: self._commit_params())

        Label(bot_row, text="Offset:").pack(side="left")
        offset_spin = Spinbox(
            bot_row,
            from_=-10.0,
            to=10.0,
            increment=0.1,
            textvariable=offset_var,
            width=6,
            command=self._commit_params,
        )
        offset_spin.pack(side="right")
        offset_spin.bind("<Return>", lambda _e: self._commit_params())

    def _build_timebase_section(self, parent: tk.Misc, params: dict[str, Any]) -> None:
        box = ttk.LabelFrame(parent, text="Timebase", padding=6)
        box.pack(fill="x", pady=(0, 6))

        row = Frame(box)
        row.pack(fill="x")
        Label(row, text="Time/div:").pack(side="left")

        self._timebase_var = tk.StringVar(value=str(params.get("timebase", "1ms/div")))
        tb_labels = [label for label, _, _ in TIMEBASES]
        tb_combo = Combobox(
            row,
            textvariable=self._timebase_var,
            values=tb_labels,
            state="readonly",
            width=12,
        )
        tb_combo.pack(side="right", fill="x", expand=True, padx=(8, 0))
        tb_combo.bind("<<ComboboxSelected>>", lambda _e: self._commit_params())

        cap_row = Frame(box)
        cap_row.pack(fill="x", pady=(4, 0))
        Label(cap_row, text="Capture:").pack(side="left")

        self._capture_mode_var = tk.StringVar(value=str(params.get("capture_mode", "Auto")))
        cap_combo = Combobox(
            cap_row,
            textvariable=self._capture_mode_var,
            values=CAPTURE_MODES,
            state="readonly",
            width=12,
        )
        cap_combo.pack(side="right", fill="x", expand=True, padx=(8, 0))
        cap_combo.bind("<<ComboboxSelected>>", lambda _e: self._commit_params())

    def _build_trigger_section(self, parent: tk.Misc, params: dict[str, Any]) -> None:
        box = ttk.LabelFrame(parent, text="Trigger", padding=6)
        box.pack(fill="x", pady=(0, 6))

        self._trig_source_var = tk.StringVar(value=str(params.get("trigger_source", "CH1")))
        self._trig_mode_var = tk.StringVar(value=str(params.get("trigger_mode", "Auto")))
        self._trig_edge_var = tk.StringVar(value=str(params.get("trigger_edge", "Rising")))
        self._trig_level_var = tk.DoubleVar(value=float(params.get("trigger_level", 0.0)))

        for label_text, var, values in (
            ("Source:", self._trig_source_var, ["CH1", "CH2", "EXT"]),
            ("Mode:", self._trig_mode_var, TRIGGER_MODES),
            ("Edge:", self._trig_edge_var, TRIGGER_EDGES),
        ):
            row = Frame(box)
            row.pack(fill="x", pady=(0, 3))
            Label(row, text=label_text, width=8).pack(side="left")
            combo = Combobox(row, textvariable=var, values=values, state="readonly")
            combo.pack(side="right", fill="x", expand=True)
            combo.bind("<<ComboboxSelected>>", lambda _e: self._commit_params())

        self._trig_slider = LabelSlider(
            box,
            text="Level:",
            from_=-5.0,
            to=5.0,
            variable=self._trig_level_var,
            command=self._on_trigger_level_slide,
            fmt="{:.2f} V",
        )
        self._trig_slider.pack(fill="x", pady=(4, 2))

        spin_row = Frame(box)
        spin_row.pack(fill="x")
        Label(spin_row, text="Fine (V):").pack(side="left")
        spin = Spinbox(
            spin_row,
            from_=-5.0,
            to=5.0,
            increment=0.05,
            textvariable=self._trig_level_var,
            width=8,
            command=self._on_trigger_spin,
        )
        spin.pack(side="right")
        spin.bind("<Return>", lambda _e: self._on_trigger_spin())

    # ------------------------------------------------------------------
    # Actions & state synchronization
    # ------------------------------------------------------------------

    def _get_scope(self) -> Any:
        if self.context is None:
            return None
        get_service = getattr(self.context, "get_service", None)
        if callable(get_service):
            return get_service("scope")
        return getattr(self.context, "scope", None)

    def _get_params(self) -> dict[str, Any]:
        state = getattr(self.context, "state", None)
        if isinstance(state, dict):
            params = state.get("params")
            if isinstance(params, dict):
                return params
            params = dict(DEFAULT_PARAMS)
            state["params"] = params
            return params
        return dict(DEFAULT_PARAMS)

    def _log(self, message: str, level: str = "INFO") -> None:
        bus = getattr(self.context, "event_bus", None)
        if bus is not None:
            bus.publish("LOG_MESSAGE", {"level": level, "message": message})

    def _handle_battery_updated(self, battery: dict[str, Any] | None) -> None:
        if self._battery_val_lbl is None:
            return
        if threading.current_thread() is threading.main_thread():
            self._update_battery_label(battery)
        else:
            self._battery_val_lbl.after(0, lambda info=battery: self._update_battery_label(info))

    def _update_battery_label(self, battery: dict[str, Any] | None) -> None:
        if self._battery_val_lbl is None:
            return
        if not isinstance(battery, dict):
            self._battery_val_lbl.configure(text="---")
            return

        level = max(0, min(100, int(battery.get("level", 0))))
        voltage_est = float(battery.get("voltage_est", 0.0))
        status = str(battery.get("status", ""))
        status_map = {
            "usb_charging": "USB Charging ⚡",
            "usb_full": "USB Full",
            "charging": "Charging ⚡",
            "discharging": "Battery",
            "full": "Full",
            "simulated": "Sim",
        }
        status_txt = status_map.get(status, "")
        text = f"{level}% (~{voltage_est:.2f}V)"
        if status_txt:
            text += f" · {status_txt}"
        eta_min = battery.get("eta_minutes")
        if isinstance(eta_min, (int, float)) and eta_min > 0:
            hrs = int(eta_min // 60)
            mins = int(eta_min % 60)
            eta_str = f"~{hrs}h{mins:02d}m" if hrs > 0 else f"~{mins}m"
            text += f" ({eta_str})"
        self._battery_val_lbl.configure(text=text)

    def _refresh_devices(self) -> None:
        scope = self._get_scope()
        names: list[str] = []
        if scope is not None and hasattr(scope, "get_device_names"):
            try:
                names = list(scope.get_device_names())
            except Exception as exc:
                self._log(f"Device scan failed: {exc}", level="ERROR")

        if self._device_combo is not None:
            self._device_combo.configure(values=names)
        if self._device_var is not None:
            current = self._device_var.get()
            if names and current not in names:
                self._device_var.set(names[0])
            elif not names:
                self._device_var.set("")

    def _toggle_connect(self) -> None:
        scope = self._get_scope()
        if scope is None:
            self._log("Scope service unavailable.", level="WARNING")
            return

        if not self._connected:
            device_id = self._device_var.get() if self._device_var is not None else ""
            try:
                scope.configure(self._collect_params())
                scope.start(device_id)
                self._connected = True
                if self._connect_btn is not None:
                    self._connect_btn.configure(text="Disconnect")
                self._log(f"Connected to {device_id or 'device'}.")
            except Exception as exc:
                self._log(f"Failed to connect: {exc}", level="ERROR")
        else:
            try:
                scope.stop()
            except Exception as exc:
                self._log(f"Error disconnecting: {exc}", level="ERROR")
            finally:
                self._connected = False
                if self._connect_btn is not None:
                    self._connect_btn.configure(text="Connect")
                self._log("Disconnected.")

    def _current_mode(self) -> str:
        scope = self._get_scope()
        if scope is not None and hasattr(scope, "mode"):
            return str(scope.mode)
        if getattr(self.context, "sim_mode", False):
            return "sim"
        return "wifi"

    def _sync_mode_ui(self) -> None:
        mode = self._current_mode()
        if self._mode_var is not None:
            self._mode_var.set(MODE_LABELS.get(mode, "WiFi"))
        if self._device_combo is not None:
            self._device_combo.configure(state="normal" if mode == "wifi" else "readonly")
        if self._wifi_setup_btn is not None:
            if mode == "wifi":
                if not self._wifi_setup_btn.winfo_manager():
                    self._wifi_setup_btn.pack(side="right", padx=(6, 0))
            else:
                if self._wifi_setup_btn.winfo_manager():
                    self._wifi_setup_btn.pack_forget()

    def _on_external_mode_changed(self, _mode: Any = None) -> None:
        self._connected = self._current_mode() == "sim"
        if self._connect_btn is not None:
            self._connect_btn.configure(text="Disconnect" if self._connected else "Connect")
        self._sync_mode_ui()
        self._refresh_devices()

    def _on_mode_selected(self) -> None:
        if self._mode_var is None:
            return
        target_mode = LABEL_TO_MODE.get(self._mode_var.get(), "wifi")
        bus = getattr(self.context, "event_bus", None)
        if bus is not None:
            bus.publish("set_transport_mode", target_mode)
        else:
            scope = self._get_scope()
            if scope is not None and hasattr(scope, "set_mode"):
                scope.set_mode(target_mode)
            self._sync_mode_ui()
            self._refresh_devices()

    def _open_wifi_setup(self) -> None:
        if self._root is None:
            return

        def _on_select(endpoint: str) -> None:
            scope = self._get_scope()
            if scope is not None and hasattr(scope, "add_wifi_endpoint"):
                scope.add_wifi_endpoint(endpoint)
            self._refresh_devices()
            if self._device_var is not None:
                self._device_var.set(endpoint)
            self._log(f"Selected WiFi endpoint {endpoint}.")

        show_wifi_setup_dialog(self._root, self.context, on_select_endpoint=_on_select)

    def _on_run(self) -> None:
        state = getattr(self.context, "state", None)
        if isinstance(state, dict):
            state["frozen_waveform"] = None
        params = self._get_params()
        params["running"] = True
        if self._trig_mode_var is not None and self._trig_mode_var.get() == "Single":
            self._trig_mode_var.set("Auto")
        self._commit_params()

    def _on_stop(self) -> None:
        params = self._get_params()
        params["running"] = False
        self._commit_params()

    def _on_single(self) -> None:
        state = getattr(self.context, "state", None)
        if isinstance(state, dict):
            state["frozen_waveform"] = None
        if self._trig_mode_var is not None:
            self._trig_mode_var.set("Single")
        params = self._get_params()
        params["running"] = True
        self._commit_params()

    def _on_trigger_level_slide(self, _value: float) -> None:
        if self._root is None:
            self._commit_params()
            return
        if self._trig_debounce_id is not None:
            try:
                self._root.after_cancel(self._trig_debounce_id)
            except Exception:
                pass
        self._trig_debounce_id = self._root.after(80, self._flush_trigger_slide)

    def _flush_trigger_slide(self) -> None:
        self._trig_debounce_id = None
        self._commit_params()

    def _on_trigger_spin(self) -> None:
        if self._trig_slider is not None and self._trig_level_var is not None:
            try:
                self._trig_slider.set(float(self._trig_level_var.get()))
            except (tk.TclError, ValueError):
                return
        self._commit_params()

    def _collect_params(self) -> dict[str, Any]:
        params = self._get_params()
        for ch_key, vars_map in self._ch_vars.items():
            params[f"{ch_key}_enabled"] = bool(vars_map["enabled"].get())
            params[f"{ch_key}_vdiv"] = str(vars_map["vdiv"].get())
            params[f"{ch_key}_coupling"] = str(vars_map["coupling"].get())
            try:
                params[f"{ch_key}_offset"] = float(vars_map["offset"].get())
            except (tk.TclError, ValueError):
                pass

        if self._timebase_var is not None:
            params["timebase"] = str(self._timebase_var.get())
        if self._capture_mode_var is not None:
            params["capture_mode"] = str(self._capture_mode_var.get())
        if self._trig_source_var is not None:
            params["trigger_source"] = str(self._trig_source_var.get())
        if self._trig_mode_var is not None:
            params["trigger_mode"] = str(self._trig_mode_var.get())
        if self._trig_edge_var is not None:
            params["trigger_edge"] = str(self._trig_edge_var.get())
        if self._trig_level_var is not None:
            try:
                params["trigger_level"] = float(self._trig_level_var.get())
            except (tk.TclError, ValueError):
                pass
        return params

    def _commit_params(self) -> None:
        params = self._collect_params()
        scope = self._get_scope()
        if scope is not None and hasattr(scope, "configure"):
            try:
                scope.configure(params)
            except Exception as exc:
                self._log(f"Configure error: {exc}", level="ERROR")

        bus = getattr(self.context, "event_bus", None)
        if bus is not None:
            bus.publish("PARAMS_CHANGED", dict(params))
