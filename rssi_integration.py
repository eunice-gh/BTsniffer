# Integrate RSSI stats into a sniffer summary xlsx and plot RSSI vs goodput/retry.
#
# - Reads all <attn>.txt files in an RSSI directory, extracts RSSI for the chosen
#   transport (BLE=0x02 / BTC=0x01), and computes avg RSSI and P95 RSSI (5th
#   percentile, since RSSI is negative).
# - Joins them onto the sniffer summary xlsx by Test case number (e.g. Test case 0
#   <-> 0.txt, matching attn0_start/attn0_end in the message log).
# - Adds "Avg RSSI (dBm)" and "P95 RSSI (dBm)" columns and rewrites the xlsx.
# - Saves a PNG: x = RSSI [dBm], left y = Goodput [kbps], right y = Retry Rate [%].

import logging
import os

import matplotlib
matplotlib.use("Agg")  # no display; safe to run off the main thread
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from processing_rssi_logs import extract_rssi, TRANSPORT_MAP

AVG_COL = "Avg RSSI (dBm)"
P95_COL = "P95 RSSI (dBm)"
GOODPUT_COL = "Goodput (kbps)"
RETRY_COL = "Retry rate (%)"
# Raw throughput column differs between the BLE and BTC summaries.
RAW_TPUT_COLS = ("Raw throughput (kbps)", "Raw data rate (kbps)")
PKTS_PER_CE_COL = "Packets per CE"
# HFP (eSCO) per-direction summary columns.
HFP_GOODPUT_C2P = "Goodput C2P (kbps)"
HFP_RETRY_C2P = "Retry rate C2P (%)"
HFP_GOODPUT_P2C = "Goodput P2C (kbps)"
HFP_RETRY_P2C = "Retry rate P2C (%)"
SHEET = "Sheet1"
RETRY_TARGET = 10.0  # reference retry rate (%) drawn as a dashed line on all plots
GOODPUT_TARGET = 50.0  # reference throughput (kbps) drawn as a dashed line on rate plots


def build_rssi_summary(rssi_dir, transport):
    code = TRANSPORT_MAP[transport]
    summary = {}
    for name in sorted(os.listdir(rssi_dir)):
        if not name.lower().endswith(".txt"):
            continue
        stem = os.path.splitext(name)[0]
        try:
            tc = int(stem)
        except ValueError:
            logging.warning("Skipping RSSI file with non-numeric name: %s", name)
            continue
        values = extract_rssi(os.path.join(rssi_dir, name), code)
        if not values:
            logging.warning("No RSSI for transport %s in %s", code, name)
            continue
        avg_rssi = float(np.mean(values))
        p95_rssi = float(np.percentile(values, 5))  # P5 == P95 for negative RSSI
        summary[tc] = (round(avg_rssi, 2), round(p95_rssi, 2))
    return summary


def _write_xlsx(df, xlsx_path):
    writer = pd.ExcelWriter(xlsx_path, engine="xlsxwriter")
    df.to_excel(writer, sheet_name=SHEET, index=False)
    worksheet = writer.sheets[SHEET]
    for i, col in enumerate(df.columns):
        width = max(df[col].apply(lambda x: len(str(x))).max(), len(col))
        worksheet.set_column(i, i, width)
    writer.close()


def _interp_x_at(x, y, target):
    # x where curve y first crosses target (linear interp). NaN-safe. Returns x or None.
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    for i in range(len(y) - 1):
        y0, y1 = y[i], y[i + 1]
        if not (np.isfinite(y0) and np.isfinite(y1)):
            continue
        if y0 == target:
            return float(x[i])
        if (y0 - target) * (y1 - target) < 0:
            frac = (target - y0) / (y1 - y0)
            return float(x[i] + frac * (x[i + 1] - x[i]))
    if len(y) and np.isfinite(y[-1]) and y[-1] == target:
        return float(x[-1])
    return None


def _mark_point(ax, px, py, text, tpos):
    # Mark a point and label it with a text box anchored in axes fraction (tpos),
    # kept clear of the plot edges; an arrow points to the marked point.
    ax.plot([px], [py], "ko", markersize=6, zorder=5)
    ax.annotate(
        text,
        xy=(px, py),
        xycoords="data",
        xytext=tpos,
        textcoords=ax.transAxes,
        ha="center",
        va="center",
        fontsize=9,
        bbox=dict(boxstyle="round", fc="lightyellow", ec="gray", alpha=0.9),
        arrowprops=dict(arrowstyle="->", color="gray"),
    )


def _add_retry_axis(ax1, x, retry, color="tab:red", label="Retry Rate [%]"):
    """Add a right y-axis with a rate curve (0-100%, ticks/grid every 10).

    Plots only finite points so the line stops at the last valid one.
    Returns (ax2, line); line is None when there is no data.
    """
    ax2 = ax1.twinx()
    ax2.set_ylabel(label, color=color)
    ax2.set_ylim(0, 100)
    ax2.set_yticks(range(0, 101, 10))
    ax2.tick_params(axis="y", labelcolor=color)
    ax2.grid(True, axis="y", alpha=0.3)
    line = None
    if retry is not None:
        mask = np.isfinite(retry)
        if mask.any():
            line = ax2.plot(x[mask], retry[mask], "s--", color=color,
                            label=label.split(" [")[0])[0]
    return ax2, line


def _legend_above(ax, handles):
    handles = [h for h in handles if h is not None]
    ax.legend(
        handles=handles,
        loc="lower center",
        bbox_to_anchor=(0.5, 1.02),
        ncol=len(handles),
        frameon=False,
    )


def _extend_worstcase(df, rssi_col, x, metric, retry):
    """Append a synthetic worst-case point when a test case has no RSSI value:
    RSSI one dB below the lowest, metric (goodput/throughput) 0, retry rate 100%.
    Returns (x, metric, retry) re-sorted by ascending RSSI.
    """
    if len(x) == 0 or not df[rssi_col].isna().any():
        return x, metric, retry
    x = np.append(x, x.min() - 1.0)
    metric = np.append(metric, 0.0)
    if retry is not None:
        retry = np.append(retry, 100.0)
    order = np.argsort(x)
    x, metric = x[order], metric[order]
    if retry is not None:
        retry = retry[order]
    return x, metric, retry


def _plot(df, png_path, title=None, goodput_target=GOODPUT_TARGET,
          rate_col=RETRY_COL, rate_label="Retry Rate [%]", rate_name="retry",
          rate_target=RETRY_TARGET):
    plot_df = df.dropna(subset=[AVG_COL, GOODPUT_COL]).sort_values(AVG_COL)
    x = plot_df[AVG_COL].to_numpy(dtype=float)
    goodput = plot_df[GOODPUT_COL].to_numpy(dtype=float)
    retry = plot_df[rate_col].to_numpy(dtype=float) if rate_col in plot_df else None
    x, goodput, retry = _extend_worstcase(df, AVG_COL, x, goodput, retry)

    fig, ax1 = plt.subplots(figsize=(8, 5))
    c_goodput = "tab:blue"
    ax1.set_xlabel("RSSI [dBm]")
    ax1.set_ylabel("Goodput [kbps]", color=c_goodput)
    handles = [ax1.plot(x, goodput, "o-", color=c_goodput, label="Goodput")[0]]
    ax1.tick_params(axis="y", labelcolor=c_goodput)
    ax1.set_ylim(bottom=0)
    ax1.grid(True, axis="x", alpha=0.3)

    c_retry = "tab:red"
    ax2, retry_line = _add_retry_axis(ax1, x, retry, color=c_retry, label=rate_label)
    if retry_line is not None:
        handles.append(retry_line)

    # Mark the RSSI at the goodput target and at the 10% rate crossing.
    if goodput_target is not None:
        x50 = _interp_x_at(x, goodput, goodput_target)
        if x50 is not None:
            _mark_point(ax1, x50, goodput_target,
                        f"@ {goodput_target:.0f} kbps\nRSSI = {x50:.1f} dBm", (0.5, 0.55))
    if retry is not None:
        x10 = _interp_x_at(x, retry, rate_target)
        if x10 is not None:
            _mark_point(ax2, x10, rate_target,
                        f"@ {rate_target:.0f}% {rate_name}\nRSSI = {x10:.1f} dBm", (0.5, 0.85))

    ax1.invert_xaxis()  # RSSI from large (less negative) to small (more negative)
    _legend_above(ax1, handles)
    if title:
        # Figure-level title sits above the legend (anchored to the axes top).
        fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(png_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def _plot_rssi_vs_attn(df, png_path, title=None):
    plot_df = df.dropna(subset=[AVG_COL]).sort_values("Test case")
    attn = plot_df["Test case"].to_numpy(dtype=float)
    avg = plot_df[AVG_COL].to_numpy(dtype=float)

    fig, ax = plt.subplots(figsize=(8, 5))
    ax.plot(attn, avg, "o-", color="tab:green")
    ax.set_xlabel("Programmable Attenuator Level [dB]")
    ax.set_ylabel("RSSI [dBm]")
    ax.grid(True, alpha=0.3)
    if title:
        fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(png_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def _plot_metric_vs_rssi(df, png_path, rssi_col, xlabel, y_col, ylabel, color, title=None,
                         goodput_target=GOODPUT_TARGET,
                         rate_col=RETRY_COL, rate_label="Retry Rate [%]", rate_name="retry",
                         rate_target=RETRY_TARGET):
    if rssi_col not in df.columns or y_col not in df.columns:
        return None
    plot_df = df.dropna(subset=[rssi_col, y_col]).sort_values(rssi_col)
    x = plot_df[rssi_col].to_numpy(dtype=float)
    y = plot_df[y_col].to_numpy(dtype=float)
    retry = plot_df[rate_col].to_numpy(dtype=float) if rate_col in plot_df else None
    x, y, retry = _extend_worstcase(df, rssi_col, x, y, retry)

    fig, ax1 = plt.subplots(figsize=(8, 5))
    ax1.set_xlabel(xlabel)
    ax1.set_ylabel(ylabel, color=color)
    handles = [ax1.plot(x, y, "o-", color=color, label=ylabel.split(" [")[0])[0]]
    ax1.tick_params(axis="y", labelcolor=color)
    ax1.set_ylim(bottom=0)
    ax1.grid(True, axis="x", alpha=0.3)

    ax2, retry_line = _add_retry_axis(ax1, x, retry, label=rate_label)
    handles.append(retry_line)

    # Mark the RSSI at the goodput target and at the 10% rate crossing.
    if goodput_target is not None:
        x50 = _interp_x_at(x, y, goodput_target)
        if x50 is not None:
            _mark_point(ax1, x50, goodput_target,
                        f"@ {goodput_target:.0f} kbps\nRSSI = {x50:.1f} dBm", (0.5, 0.55))
    if retry is not None:
        x10 = _interp_x_at(x, retry, rate_target)
        if x10 is not None:
            _mark_point(ax2, x10, rate_target,
                        f"@ {rate_target:.0f}% {rate_name}\nRSSI = {x10:.1f} dBm", (0.5, 0.85))

    ax1.invert_xaxis()  # RSSI from large (less negative) to small (more negative)
    _legend_above(ax1, handles)
    if title:
        fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(png_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return png_path


def integrate_rssi(xlsx_path, rssi_dir, transport, png_path=None, title=None,
                   goodput_target=GOODPUT_TARGET,
                   rate_col=RETRY_COL, rate_label="Retry Rate [%]", rate_name="retry",
                   rate_target=RETRY_TARGET):
    """Add RSSI columns to the xlsx and save plots.

    Returns (png_paths, n_matched) where png_paths is a list of saved figure paths.
    """
    summary = build_rssi_summary(rssi_dir, transport)
    if not summary:
        raise ValueError(f"No RSSI values found in {rssi_dir}")

    df = pd.read_excel(xlsx_path, sheet_name=SHEET)
    if "Test case" not in df.columns:
        raise ValueError(f"'Test case' column not found in {xlsx_path}")

    df[AVG_COL] = df["Test case"].map(lambda tc: summary.get(int(tc), (None, None))[0])
    df[P95_COL] = df["Test case"].map(lambda tc: summary.get(int(tc), (None, None))[1])
    n_matched = int(df[AVG_COL].notna().sum())

    _write_xlsx(df, xlsx_path)

    base = os.path.splitext(xlsx_path)[0]
    if png_path is None:
        png_path = base + "_goodput_vs_avg.png"
    _plot(df, png_path, title=title, goodput_target=goodput_target,
          rate_col=rate_col, rate_label=rate_label, rate_name=rate_name, rate_target=rate_target)

    png_paths = [png_path]
    attn_png_path = base + "_rssi_vs_attn.png"
    _plot_rssi_vs_attn(df, attn_png_path, title=title)
    png_paths.append(attn_png_path)

    raw_col = next((c for c in RAW_TPUT_COLS if c in df.columns), None)
    rate_kw = dict(goodput_target=goodput_target, rate_col=rate_col,
                   rate_label=rate_label, rate_name=rate_name, rate_target=rate_target)
    more = [
        _plot_metric_vs_rssi(
            df, base + "_goodput_vs_p95.png", P95_COL, "P95 RSSI [dBm]",
            GOODPUT_COL, "Goodput [kbps]", "tab:blue", title=title, **rate_kw,
        ),
    ]
    if raw_col:
        more.append(_plot_metric_vs_rssi(
            df, base + "_tput_vs_p95.png", P95_COL, "P95 RSSI [dBm]",
            raw_col, "Raw throughput [kbps]", "tab:orange", title=title, **rate_kw,
        ))
        more.append(_plot_metric_vs_rssi(
            df, base + "_tput_vs_avg.png", AVG_COL, "Avg RSSI [dBm]",
            raw_col, "Raw throughput [kbps]", "tab:orange", title=title, **rate_kw,
        ))
    more.append(_plot_metric_vs_rssi(
        df, base + "_pkts_per_ce_vs_avg.png", AVG_COL, "Avg RSSI [dBm]",
        PKTS_PER_CE_COL, "Packets per CE", "tab:purple", title=title, **rate_kw,
    ))
    png_paths += [p for p in more if p]

    return png_paths, n_matched


def _plot_hfp_combined(df, png_path, title=None):
    """One figure, four curves vs Avg RSSI:
      left axis  (Goodput [kbps], from 0): C2P Goodput, P2C Goodput
      right axis (% , 0-100 step 10):       C2P Retry rate, P2C Retry rate
    """
    if AVG_COL not in df.columns or HFP_GOODPUT_C2P not in df.columns:
        return None
    plot_df = df.dropna(subset=[AVG_COL]).sort_values(AVG_COL)
    x = plot_df[AVG_COL].to_numpy(dtype=float)

    def col(name):
        return plot_df[name].to_numpy(dtype=float) if name in plot_df else None

    gp_c2p, rt_c2p = col(HFP_GOODPUT_C2P), col(HFP_RETRY_C2P)
    gp_p2c, rt_p2c = col(HFP_GOODPUT_P2C), col(HFP_RETRY_P2C)
    # When goodput is 0 (link failed), show retry rate as 100%.
    if gp_c2p is not None and rt_c2p is not None:
        rt_c2p = np.where(gp_c2p == 0, 100.0, rt_c2p)
    if gp_p2c is not None and rt_p2c is not None:
        rt_p2c = np.where(gp_p2c == 0, 100.0, rt_p2c)

    handles = []

    fig, ax1 = plt.subplots(figsize=(8, 5))
    ax1.set_xlabel("RSSI [dBm]")
    ax1.set_ylabel("Goodput [kbps]")
    ax1.grid(True, axis="x", alpha=0.3)

    ax2 = ax1.twinx()
    ax2.set_ylabel("Retry rate [%]")
    ax2.set_ylim(0, 100)
    ax2.set_yticks(range(0, 101, 10))
    ax2.grid(True, axis="y", alpha=0.3)

    def line(ax, y, label, color, style):
        if y is None:
            return
        m = np.isfinite(y)
        if m.any():
            handles.append(ax.plot(x[m], y[m], style, color=color, label=label)[0])

    line(ax1, gp_c2p, "C2P Goodput", "tab:blue", "o-")
    line(ax1, gp_p2c, "P2C Goodput", "tab:green", "^-")
    line(ax2, rt_c2p, "C2P Retry rate", "tab:red", "s--")
    line(ax2, rt_p2c, "P2C Retry rate", "tab:orange", "d--")

    # Mark the RSSI where each retry curve crosses 10% and label it next to the
    # point, offset toward the clear band (higher RSSI / upward) with an arrow.
    def cross(rt, color, name, tpos):
        if rt is None:
            return
        xr = _interp_x_at(x, rt, RETRY_TARGET)
        if xr is None:
            return
        ax2.plot([xr], [RETRY_TARGET], "o", color=color, markersize=7,
                 markeredgecolor="black", zorder=6)
        ax2.annotate(
            f"{name} @ {RETRY_TARGET:.0f}% retry\nRSSI = {xr:.1f} dBm",
            xy=(xr, RETRY_TARGET), xycoords="data",
            xytext=tpos, textcoords="offset points",
            ha="right", va="center", fontsize=9,
            bbox=dict(boxstyle="round", fc="lightyellow", ec=color, alpha=0.9),
            arrowprops=dict(arrowstyle="->", color=color),
        )

    cross(rt_c2p, "tab:red", "C2P", (-20, 75))
    cross(rt_p2c, "tab:orange", "P2C", (-20, 30))

    ax1.set_ylim(bottom=0)  # set after plotting so the top autoscales to the data
    ax1.invert_xaxis()  # RSSI large (less negative) on the left
    ax1.legend(handles=handles, loc="lower center", bbox_to_anchor=(0.5, 1.02),
               ncol=2, frameon=False)
    if title:
        fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(png_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return png_path


def _plot_rssi_vs_attn_simple(df, png_path, title=None):
    plot_df = df.dropna(subset=[AVG_COL]).sort_values("Test case")
    attn = plot_df["Test case"].to_numpy(dtype=float)
    avg = plot_df[AVG_COL].to_numpy(dtype=float)

    fig, ax = plt.subplots(figsize=(8, 5))
    ax.plot(attn, avg, "o-", color="tab:green")
    ax.set_xlabel("Programmable Attenuation Level [dB]")
    ax.set_ylabel("RSSI [dBm]")
    ax.grid(True, alpha=0.3)
    if title:
        fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(png_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return png_path


def integrate_rssi_hfp(xlsx_path, rssi_dir, transport="btc", title=None):
    """Add Avg/P95 RSSI columns to an HFP summary xlsx and save a combined plot
    (C2P/P2C Goodput on the left axis, C2P/P2C Retry rate on the right axis).

    Returns (png_paths, n_matched).
    """
    summary = build_rssi_summary(rssi_dir, transport)
    if not summary:
        raise ValueError(f"No RSSI values found in {rssi_dir}")

    df = pd.read_excel(xlsx_path, sheet_name=SHEET)
    if "Test case" not in df.columns:
        raise ValueError(f"'Test case' column not found in {xlsx_path}")

    df[AVG_COL] = df["Test case"].map(lambda tc: summary.get(int(tc), (None, None))[0])
    df[P95_COL] = df["Test case"].map(lambda tc: summary.get(int(tc), (None, None))[1])
    n_matched = int(df[AVG_COL].notna().sum())

    _write_xlsx(df, xlsx_path)

    base = os.path.splitext(xlsx_path)[0]
    png_paths = []
    p = _plot_hfp_combined(df, base + "_hfp_goodput_per_vs_avg.png", title=title)
    if p:
        png_paths.append(p)
    p = _plot_rssi_vs_attn_simple(df, base + "_hfp_rssi_vs_attn.png", title=title)
    if p:
        png_paths.append(p)
    return png_paths, n_matched
