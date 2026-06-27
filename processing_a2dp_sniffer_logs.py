# For A2DP / BR-EDR ACL Sniffer log post-processing, v0
# Example usage:
#   python3 processing_a2dp_sniffer_logs.py -tx <tx_id> -rx <rx_id> \
#       -d <data_csv> -m <msg_csv> -o <out_xlsx> --app A2DP
#
# A2DP media rides on ACL (DH/2-DH/3-DH packets). The Ellisys export COLLAPSES a
# packet's retransmissions into a single row and reports the count in the
# 'Data Retries' column (same as the HFP/eSCO export), so retransmissions are read
# from 'Data Retries' -- NOT by looking for repeated sequence numbers.
#
# Per forward (tx_id -> rx_id) media packet that passes CRC:
#   air transmissions = 1 + Data Retries
#   raw bytes        += payload * (1 + Data Retries)
#   good bytes       += payload   (only if Status == 'OK', i.e. acknowledged)
#   retransmissions  += Data Retries
# Retry rate = retransmissions / (retransmissions + packets).
#
# NOTE: --app selects the media Application label; confirm it against your export
# (the A2DP audio stream is often 'A/V', sometimes 'A2DP'/'AVDTP').

import logging
import argparse
import sys
import os
import csv
import numpy as np
import pandas as pd

logging.basicConfig(level=logging.INFO)
parser = argparse.ArgumentParser()
parser.add_argument('-tx', help='Transmitter ID (substring match)')
parser.add_argument('-rx', help='Receiver ID (substring match)')
parser.add_argument('-d', help='Data sniffer log csv file path')
parser.add_argument('-m', help='Message sniffer log csv file path')
parser.add_argument('-o', help='Output xlsx file path')
parser.add_argument('--app', default='A/V',
                    help="Comma-separated Application label(s) of the media stream. Default: A/V")
parser.add_argument('-ts', type=float,
                    help='Full-file mode start time (s), used only when no message log')
parser.add_argument('-te', type=float,
                    help='Full-file mode end time (s), used only when no message log')
args = parser.parse_args(sys.argv[1:])

print('')
tx_id = args.tx
if tx_id is None:
    logging.error('Missing transmitter id!')
    exit()

rx_id = args.rx
if rx_id is None:
    logging.error('Missing receiver id!')
    exit()

log_file_path = args.d
if log_file_path is None:
    logging.error('Missing data sniffer log csv file path!')
    exit()

msg_file_path = args.m
if msg_file_path is None:
    logging.info('No message sniffer log csv file path! Will calculate the whole data file instead.')

output_file_path = args.o
if output_file_path is None:
    output_file_path = './a2dp_summary.xlsx'

app_set = {a.strip() for a in args.app.split(',') if a.strip()}
full_start = args.ts if args.ts is not None else 0.0
full_end = args.te if args.te is not None else float('inf')

# CRC column tokens that indicate a valid packet (Ellisys uses 'Valid').
CRC_VALID_TOKENS = ('valid', 'ok', 'good', 'pass', 'passed', 'true')


def is_crc_valid(crc):
    return str(crc).strip().lower() in CRC_VALID_TOKENS


def parse_payload(cell):
    # e.g. "'339' bytes" or "339 bytes" -> 339; empty -> 0
    if not cell:
        return 0
    head = cell.split('byte')[0]
    digits = ''.join(ch for ch in head if ch.isdigit())
    return int(digits) if digits else 0


def parse_int(cell):
    s = str(cell).strip()
    return int(s) if s.lstrip('-').isdigit() else 0


def read_msg_log():
    all_data = {}
    with open(msg_file_path) as msg_file:
        csv_reader = csv.reader(msg_file, delimiter=',')
        line_count = 0
        for row in csv_reader:
            if line_count == 0:
                idx_item = row.index('Item')
                idx_time = row.index('Time')
            else:
                item = row[idx_item]
                t = float(row[idx_time])
                tc = int(item.split('_')[0].split('n')[1])  # e.g. attn0_start -> 0
                tag = item.split('_')[-1]  # 'START' or 'END'
                if tag.upper() == 'START':
                    all_data[tc] = [t]
                elif tag.upper() == 'END':
                    if tc in all_data.keys():
                        all_data[tc].append(t)
                    else:
                        logging.error('Did not find test case start time stamp before it ends: ' + item)
                        exit()
                else:
                    logging.error('Unexpected message in message log file: ' + item)
                    exit()
            line_count += 1
    return all_data


def generate_test_time_list(msg_dict):
    tc_list = sorted(list(msg_dict.keys()))
    time_list = []
    for i in tc_list:
        if len(msg_dict[i]) == 2:
            time_list.append([i, msg_dict[i][0], msg_dict[i][1]])
        else:
            logging.warning('TC' + str(i) + ' time stamps not expected:')
            print(msg_dict[i])
    return time_list


def new_counters():
    return {
        'flag_tx_sent': False,
        'total_good_bytes': 0,
        'total_bytes': 0,
        'total_rtx_pkts': 0,
        'total_err_pkts': 0,
        'total_num_pkts': 0,
        'total_num_bdr': 0,
        'total_num_edr2': 0,
        'total_num_edr3': 0,
        'tx_pwr': [],
        'rx_pwr': [],
        'pkt_start': 0.0,
        'pkt_end': 0.0,
    }


def finalize(c, tc, time_start, time_end, flag_full_file):
    if flag_full_file:
        duration = c['pkt_end'] - c['pkt_start']
        start, end = c['pkt_start'], c['pkt_end']
    else:
        duration = time_end - time_start
        start, end = time_start, time_end
    tput = c['total_bytes'] * 8 / 1000 / duration if duration > 0 else None
    gput = c['total_good_bytes'] * 8 / 1000 / duration if duration > 0 else None
    total_tx = c['total_rtx_pkts'] + c['total_num_pkts']
    rtx_rate = 100. * c['total_rtx_pkts'] / total_tx if total_tx else None
    per = 100. * c['total_err_pkts'] / c['total_num_pkts'] if c['total_num_pkts'] else None
    return {
        'start_time': start,
        'end_time': end,
        'total_num_pkts': c['total_num_pkts'],
        'total_rtx_pkts': c['total_rtx_pkts'],
        'total_err_pkts': c['total_err_pkts'],
        'total_tx': total_tx,
        'total_tput': tput,
        'total_gput': gput,
        'rtx_rate': rtx_rate,
        'per': per,
        'total_num_bdr': c['total_num_bdr'],
        'total_num_edr2': c['total_num_edr2'],
        'total_num_edr3': c['total_num_edr3'],
        'avg_tx_pwr': float(np.mean(c['tx_pwr'])) if c['tx_pwr'] else None,
        'avg_rx_pwr': float(np.mean(c['rx_pwr'])) if c['rx_pwr'] else None,
    }


def get_stats(test_time_list):
    tc_idx = 0
    if len(test_time_list) > 0:
        flag_full_file = False
        tc = test_time_list[tc_idx][0]
        time_start = test_time_list[tc_idx][1]
        time_end = test_time_list[tc_idx][2]
    else:
        flag_full_file = True
        tc = 0
        time_start = full_start
        time_end = full_end

    all_data = {}
    c = new_counters()
    crc_seen = 0
    crc_valid = 0

    with open(log_file_path) as log_file:
        csv_reader = csv.reader(log_file, delimiter=',')
        logging.info("Processing for TC" + str(tc) + "...")

        header_row = next(csv_reader)
        idx_tx = header_row.index('Transmitter')
        idx_rx = header_row.index('Receiver')
        idx_time = header_row.index('Time')
        idx_payload = (header_row.index('User Payload') if 'User Payload' in header_row
                       else header_row.index('Payload'))
        idx_pwr = header_row.index('RSSI')
        idx_rate = header_row.index('Payload Bit Rate')
        idx_crc = header_row.index('CRC')
        idx_app = header_row.index('Application')
        idx_dretry = header_row.index('Data Retries')
        idx_status = header_row.index('Status') if 'Status' in header_row else None

        for row in csv_reader:
            t = float(row[idx_time])
            if time_start <= t <= time_end:
                tx_f, rx_f = row[idx_tx], row[idx_rx]
                forward = tx_id in tx_f and rx_id in rx_f
                reverse = rx_id in tx_f and tx_id in rx_f
                if not (forward or reverse):
                    continue

                pwr = float(row[idx_pwr].split('dBm')[0].strip()) if row[idx_pwr] else None

                if forward:
                    # Only the media data stream counts as forward data.
                    if app_set and row[idx_app] not in app_set:
                        continue
                    crc_seen += 1
                    if not is_crc_valid(row[idx_crc]):
                        continue
                    crc_valid += 1

                    payload = parse_payload(row[idx_payload])
                    dretry = parse_int(row[idx_dretry])  # retransmissions of this packet
                    current = 1 + dretry                 # total air transmissions
                    phy_rate = row[idx_rate].split('Mbps')[0].strip() if row[idx_rate] else -1
                    status = row[idx_status] if idx_status is not None else 'OK'

                    c['total_num_pkts'] += 1
                    c['total_rtx_pkts'] += dretry
                    if dretry > 0:
                        c['total_err_pkts'] += 1  # packet needed >=1 retransmission
                    c['total_bytes'] += payload * current  # raw air bytes incl retries
                    if status == 'OK':                     # delivered (acknowledged)
                        c['total_good_bytes'] += payload
                    if pwr is not None:
                        c['tx_pwr'].append(pwr)
                    if phy_rate == '1':
                        c['total_num_bdr'] += 1
                    elif phy_rate == '2':
                        c['total_num_edr2'] += 1
                    elif phy_rate == '3':
                        c['total_num_edr3'] += 1

                    if not c['flag_tx_sent']:
                        c['flag_tx_sent'] = True
                        if flag_full_file:
                            c['pkt_start'] = t
                    if flag_full_file:
                        c['pkt_end'] = t

                elif reverse:
                    # Reverse packets (ACKs / NULL) -- collect Rx power only.
                    if pwr is not None:
                        c['rx_pwr'].append(pwr)

            elif t > time_end:
                all_data[tc] = finalize(c, tc, time_start, time_end, flag_full_file)
                tc_idx += 1
                if tc_idx < len(test_time_list):
                    tc = test_time_list[tc_idx][0]
                    time_start = test_time_list[tc_idx][1]
                    time_end = test_time_list[tc_idx][2]
                    c = new_counters()
                    logging.info("Processing for TC" + str(tc) + "...")
                else:
                    break

    if flag_full_file:
        logging.info(f"pkt_start: {c['pkt_start']}, pkt_end: {c['pkt_end']}")
        all_data[tc] = finalize(c, tc, time_start, time_end, flag_full_file)
        logging.info("Processing for TC" + str(tc) + "...")

    if crc_seen and not crc_valid:
        logging.warning(
            'No CRC-valid packets found in window. Check the CRC column tokens '
            '(expected one of %s).' % (CRC_VALID_TOKENS,)
        )

    return all_data


def save_data_frame(data_dict, excel_file_path):
    keys = [
        ('Test case', 'tc'),
        ('Start time (s)', 'start_time'),
        ('End time (s)', 'end_time'),
        ('# of BDR packets', 'total_num_bdr'),
        ('# of EDR2 packets', 'total_num_edr2'),
        ('# of EDR3 packets', 'total_num_edr3'),
        ('Total # of packets', 'total_num_pkts'),
        ('Total retries', 'total_rtx_pkts'),
        ('Total transmissions (incl retries)', 'total_tx'),
        ('Raw throughput (kbps)', 'total_tput'),
        ('Goodput (kbps)', 'total_gput'),
        ('Retry rate (%)', 'rtx_rate'),
        ('PER (%)', 'per'),
        ('Avg Tx packets power (dBm)', 'avg_tx_pwr'),
        ('Avg Rx packets power (dBm)', 'avg_rx_pwr'),
    ]
    cols = {label: [] for label, _ in keys}
    for tc in data_dict:
        for label, field in keys:
            cols[label].append(tc if field == 'tc' else data_dict[tc][field])

    writer = pd.ExcelWriter(excel_file_path, engine="xlsxwriter")
    df = pd.DataFrame({k: pd.Series(v) for k, v in cols.items()})
    df.to_excel(writer, sheet_name='Sheet1', index=False, startrow=0, startcol=0)
    worksheet = writer.sheets['Sheet1']
    for i, col in enumerate(df.columns):
        width = max(df[col].apply(lambda x: len(str(x))).max(), len(col))
        worksheet.set_column(i, i, width)
    writer.close()


def main():
    if msg_file_path is not None:
        msg_dict = read_msg_log()
        time_list = generate_test_time_list(msg_dict)
        return get_stats(time_list)
    return get_stats([])


if __name__ == '__main__':
    if os.path.basename(log_file_path).split('.')[-1] != 'csv':
        logging.error('Input data sniffer log file is not a csv file!')
        exit()
    elif msg_file_path is not None and os.path.basename(msg_file_path).split('.')[-1] != 'csv':
        logging.error('Input message sniffer log file is not a csv file!')
        exit()
    else:
        logging.info('Processing A2DP/ACL sniffer log files (app filter: %s)...' % (app_set,))
        all_result = main()
        save_data_frame(all_result, output_file_path)
