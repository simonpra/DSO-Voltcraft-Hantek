"""WiFi discovery, handshake probe, and Station-mode (SSID) setup dialog."""

from __future__ import annotations

import threading
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from src.core.device.wifi_discovery import (
    ScopeProbeResult,
    get_local_ipv4,
    provision_wifi_sta,
    scan_candidate_hosts,
    scan_subnet_for_scope,
)
from src.utils.constants import WIFI_DEFAULT_HOST


def show_wifi_setup_dialog(
    parent: tk.Misc,
    context: Any,
    on_select_endpoint: Callable[[str], None] | None = None,
) -> tk.Toplevel:
    """Open the modal WiFi discovery & Station-mode (SSID) provisioning dialog."""
    win = tk.Toplevel(parent)
    win.title("WiFi Scope Setup & Discovery")
    win.geometry("560x520")
    win.minsize(480, 440)
    win.transient(parent.winfo_toplevel())

    results_store: list[ScopeProbeResult] = []
    busy_var = tk.BooleanVar(value=False)

    def _log_local(msg: str) -> None:
        def _append() -> None:
            if not win.winfo_exists():
                return
            log_text.configure(state="normal")
            log_text.insert("end", msg + "\n")
            log_text.see("end")
            log_text.configure(state="disabled")

        win.after(0, _append)

        bus = getattr(context, "event_bus", None)
        if bus is not None:
            win.after(0, lambda: bus.publish("LOG_MESSAGE", {"level": "INFO", "message": msg}))

    def _set_busy(active: bool) -> None:
        def _apply() -> None:
            if not win.winfo_exists():
                return
            busy_var.set(active)
            state = "disabled" if active else "normal"
            probe_ap_btn.configure(state=state)
            scan_lan_btn.configure(state=state)
            provision_btn.configure(state=state)

        win.after(0, _apply)

    def _populate_results(results: list[ScopeProbeResult]) -> None:
        def _apply() -> None:
            if not win.winfo_exists():
                return
            results_store.clear()
            results_store.extend(results)
            results_list.delete(0, "end")
            if not results:
                results_list.insert("end", "(No open IDSO1070 TCP endpoints found)")
                return
            for res in results:
                tag = "IDSO1070 OK" if res.is_idso1070 else "TCP Open"
                extra = []
                if res.device_name:
                    extra.append(res.device_name)
                if res.arm_version:
                    extra.append(f"ARM={res.arm_version}")
                if res.fpga_version:
                    extra.append(f"FPGA={res.fpga_version}")
                if res.mico_config_detected:
                    extra.append("MiCO:8000")
                suffix = f" [{' | '.join(extra)}]" if extra else ""
                results_list.insert("end", f"{res.endpoint} — {tag}{suffix}")
            results_list.selection_set(0)

        win.after(0, _apply)

    def _run_probe(scan_lan: bool) -> None:
        if busy_var.get():
            return
        _set_busy(True)

        def _worker() -> None:
            try:
                if scan_lan:
                    local_ip = get_local_ipv4()
                    _log_local(
                        f"Scanning local /24 subnet around {local_ip or 'unknown'} for IDSO1070..."
                    )
                    found = scan_subnet_for_scope()
                else:
                    _log_local("Probing default IDSO1070 AP addresses and candidate TCP ports...")
                    found = scan_candidate_hosts()

                _populate_results(found)
                if found:
                    _log_local(f"Discovery complete: {len(found)} open endpoint(s) found.")
                    for res in found:
                        _log_local(
                            f"  • {res.endpoint} | idso1070={res.is_idso1070} | "
                            f"mico_config={res.mico_config_detected}"
                        )
                else:
                    _log_local(
                        "No responding endpoints found. Make sure the board is powered on and "
                        "connected to the same WiFi network (or join its default AP)."
                    )
            except Exception as exc:
                _log_local(f"Probe failed: {exc}")
            finally:
                _set_busy(False)

        threading.Thread(target=_worker, name="IDSO1070-WiFiProbe", daemon=True).start()

    def _use_selected() -> None:
        sel = results_list.curselection()
        if not sel or sel[0] >= len(results_store):
            return
        endpoint = results_store[sel[0]].endpoint
        if on_select_endpoint is not None:
            on_select_endpoint(endpoint)
        win.destroy()

    def _run_provision() -> None:
        if busy_var.get():
            return
        ssid = ssid_var.get().strip()
        password = pass_var.get()
        scope_host = scope_host_var.get().strip() or WIFI_DEFAULT_HOST
        if not ssid:
            _log_local("Please enter the target WiFi SSID first.")
            return

        _set_busy(True)

        def _worker() -> None:
            try:
                _log_local(
                    f"Checking Station-mode (STA) provisioning on {scope_host} for SSID '{ssid}'..."
                )
                outcome = provision_wifi_sta(ssid=ssid, password=password, scope_host=scope_host)
                _log_local(outcome.message)
            except Exception as exc:
                _log_local(f"Provisioning error: {exc}")
            finally:
                _set_busy(False)

        threading.Thread(target=_worker, name="IDSO1070-WiFiProvision", daemon=True).start()

    # ------------------------------------------------------------------
    # Section 1: Discovery & Probe
    # ------------------------------------------------------------------
    disc_box = ttk.LabelFrame(win, text="1. Discover / Probe Oscilloscope", padding=8)
    disc_box.pack(fill="x", padx=10, pady=(10, 6))

    btn_row = ttk.Frame(disc_box)
    btn_row.pack(fill="x", pady=(0, 6))
    probe_ap_btn = ttk.Button(
        btn_row,
        text="Probe AP Defaults",
        command=lambda: _run_probe(scan_lan=False),
    )
    probe_ap_btn.pack(side="left", padx=(0, 6))

    scan_lan_btn = ttk.Button(
        btn_row,
        text="Scan Local LAN (/24)",
        command=lambda: _run_probe(scan_lan=True),
    )
    scan_lan_btn.pack(side="left", padx=(0, 6))

    use_btn = ttk.Button(btn_row, text="Use Selected Endpoint", command=_use_selected)
    use_btn.pack(side="right")

    results_list = tk.Listbox(disc_box, height=5)
    results_list.pack(fill="x")
    results_list.bind("<Double-Button-1>", lambda _e: _use_selected())

    # ------------------------------------------------------------------
    # Section 2: Station Mode (Join Existing WiFi Router)
    # ------------------------------------------------------------------
    sta_box = ttk.LabelFrame(
        win,
        text="2. Join Existing WiFi Network (Station / Indirect Mode)",
        padding=8,
    )
    sta_box.pack(fill="x", padx=10, pady=6)

    ttk.Label(
        sta_box,
        text=(
            "Connect your Mac to the scope's AP (default password: 1234567890), "
            "enter your home/lab WiFi SSID below, then apply and hold the board's "
            "EasyLink button to reboot into Station mode."
        ),
        wraplength=510,
        justify="left",
    ).pack(fill="x", pady=(0, 8))

    form = ttk.Frame(sta_box)
    form.pack(fill="x")
    form.columnconfigure(1, weight=1)

    scope_host_var = tk.StringVar(value=WIFI_DEFAULT_HOST)
    ssid_var = tk.StringVar(value="")
    pass_var = tk.StringVar(value="")
    show_pass_var = tk.BooleanVar(value=False)

    ttk.Label(form, text="Scope AP IP:").grid(row=0, column=0, sticky="w", pady=2, padx=(0, 8))
    ttk.Entry(form, textvariable=scope_host_var).grid(row=0, column=1, sticky="ew", pady=2)

    ttk.Label(form, text="Target SSID:").grid(row=1, column=0, sticky="w", pady=2, padx=(0, 8))
    ttk.Entry(form, textvariable=ssid_var).grid(row=1, column=1, sticky="ew", pady=2)

    ttk.Label(form, text="WiFi Password:").grid(row=2, column=0, sticky="w", pady=2, padx=(0, 8))
    pass_entry = ttk.Entry(form, textvariable=pass_var, show="*")
    pass_entry.grid(row=2, column=1, sticky="ew", pady=2)

    def _toggle_password() -> None:
        pass_entry.configure(show="" if show_pass_var.get() else "*")

    action_row = ttk.Frame(sta_box)
    action_row.pack(fill="x", pady=(6, 0))
    ttk.Checkbutton(
        action_row,
        text="Show password",
        variable=show_pass_var,
        command=_toggle_password,
    ).pack(side="left")
    provision_btn = ttk.Button(
        action_row,
        text="Configure Station Mode",
        command=_run_provision,
    )
    provision_btn.pack(side="right")

    # ------------------------------------------------------------------
    # Log output
    # ------------------------------------------------------------------
    log_box = ttk.LabelFrame(win, text="Diagnostics", padding=6)
    log_box.pack(fill="both", expand=True, padx=10, pady=(6, 10))
    log_text = tk.Text(log_box, height=7, state="disabled", wrap="word")
    log_text.pack(fill="both", expand=True)

    _log_local("Ready. Power on the iDSO1070A and click 'Probe AP Defaults' or 'Scan Local LAN'.")
    return win
