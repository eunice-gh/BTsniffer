# Process RSSI from BQR (btif_bqr) txt logs.
# Loops over all .txt files in a directory, extracts RSSI values for the chosen
# transport (BLE = Transport 0x02, BTC = Transport 0x01), and reports the average
# RSSI and the P95 RSSI (computed as the 5th percentile, since RSSI is negative)
# per file. Results are written to a CSV: attn (txt file name without extension),
# avg RSSI, P95 RSSI.
#
# Example usage:
#   python3 processing_rssi_logs.py -i <txt_dir> -t ble -o rssi_summary.csv

import argparse
import csv
import logging
import os
import re
import sys

import numpy as np

logging.basicConfig(level=logging.INFO)

TRANSPORT_MAP = {"ble": "0x02", "btc": "0x01"}
RSSI_RE = re.compile(r"RSSI:\s*(-?\d+)")
TRANSPORT_RE = re.compile(r"Transport:\s*(0x[0-9a-fA-F]+)")


def extract_rssi(file_path, transport_code):
    rssi_values = []
    with open(file_path, "r", errors="ignore") as f:
        for line in f:
            t_match = TRANSPORT_RE.search(line)
            if not t_match or t_match.group(1).lower() != transport_code.lower():
                continue
            r_match = RSSI_RE.search(line)
            if r_match:
                rssi_values.append(int(r_match.group(1)))
    return rssi_values


def attn_sort_key(name):
    # Sort numerically when the file name (without extension) is an integer.
    stem = os.path.splitext(name)[0]
    try:
        return (0, int(stem))
    except ValueError:
        return (1, stem)


def main():
    parser = argparse.ArgumentParser(description="Process RSSI from BQR txt logs.")
    parser.add_argument("-i", required=True, help="Input directory containing .txt files")
    parser.add_argument(
        "-t", default="ble", choices=["ble", "btc"],
        help="Transport type: ble (0x02) or btc (0x01). Default: ble",
    )
    parser.add_argument("-o", help="Output csv file path. Default: <input_dir>/rssi_summary.csv")
    args = parser.parse_args(sys.argv[1:])

    input_dir = args.i
    if not os.path.isdir(input_dir):
        logging.error("Input directory not found: %s", input_dir)
        exit()

    transport_code = TRANSPORT_MAP[args.t]
    output_file = args.o or os.path.join(input_dir, "rssi_summary.csv")

    txt_files = sorted(
        (f for f in os.listdir(input_dir) if f.lower().endswith(".txt")),
        key=attn_sort_key,
    )
    if not txt_files:
        logging.error("No .txt files found in: %s", input_dir)
        exit()

    rows = []
    for name in txt_files:
        path = os.path.join(input_dir, name)
        rssi_values = extract_rssi(path, transport_code)
        attn = os.path.splitext(name)[0]
        if not rssi_values:
            logging.warning("No RSSI for transport %s in %s", transport_code, name)
            rows.append([attn, None, None])
            continue
        avg_rssi = float(np.mean(rssi_values))
        p95_rssi = float(np.percentile(rssi_values, 5))  # P5 == P95 for negative RSSI
        logging.info(
            "%s: %d samples, avg=%.2f, P95=%.2f", name, len(rssi_values), avg_rssi, p95_rssi
        )
        rows.append([attn, round(avg_rssi, 2), round(p95_rssi, 2)])

    with open(output_file, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["attn", "avg RSSI", "P95 RSSI"])
        writer.writerows(rows)

    logging.info("Wrote %d rows to %s", len(rows), output_file)


if __name__ == "__main__":
    main()
