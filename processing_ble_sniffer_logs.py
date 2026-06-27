# For BLE Sniffer logs post-processing, v0
# Example usage: python3 processing_ble_sniffer_logs.py -d <data_csv_file_path> -m <msg_csv_file_path> -o <result_output_path>
# 
# This would only count the link from Tx to Rx. Please be award of tx_id and rx_id.
#
# v0 logic to determine reTx/effective payload:
# After transmitting a packet A w/ CRC, if
# a. the next packet B w/ CRC from transmitter has a different sequence number, A is successfully transmitted
# b. the next packet B w/ CRC from transmitter has the same sequence number, A failed and B likely is a retransmission
# of A
# c. Also check packets from receiver, if ACK bit was ever set in any packets between A and B

import logging
import argparse
import sys
import os
import csv
import numpy as np
import pandas as pd
import re

#rx_id = "HN 000S"
#rx_id = "58:C7:52:94:E6:21" #"Nylo"
#tx_id = "60:81:B2:5E:D7:29"

logging.basicConfig(level=logging.INFO)
parser = argparse.ArgumentParser()
parser.add_argument('-tx', help='Transmitter ID')
parser.add_argument('-rx', help='Receiver ID')
parser.add_argument('-d', help='Data sniffer log csv file path')
parser.add_argument('-m', help='Message sniffer log csv file path')
parser.add_argument('-o', help='Output xlsx file path')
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
    output_file_path = './sniffer_summary.xlsx'

# Full-file mode window (when no message log). Defaults to the whole capture.
full_start = args.ts if args.ts is not None else 0.0
full_end = args.te if args.te is not None else float('inf')

# CRC column tokens that indicate a valid packet. Adjust to match your Ellisys
# export if needed (the BTC export uses 'Valid').
CRC_VALID_TOKENS = ('valid', 'ok', 'good', 'pass', 'passed', 'true')


def is_crc_valid(crc):
    return str(crc).strip().lower() in CRC_VALID_TOKENS


def is_ack(tag):
    return tag is not None and str(tag).strip().upper() == 'ACK'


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
                tc = int(item.split('_')[0].split('n')[1])
                #tc = int(item.split('_')[1])
                #tc = int(item.split('TC')[1].split('_')[0])
                tag = item.split('_')[-1]  # Tag marks 'START' or 'END' of each test case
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
    # Generate test time list for all test cases
    tc_list = sorted(list(msg_dict.keys()))
    time_list = []
    for i in tc_list:
        if len(msg_dict[i]) == 2:
            #t1 = np.ceil(msg_dict[i][0])
            #t2 = np.floor(msg_dict[i][1])
            t1 = msg_dict[i][0]
            t2 = msg_dict[i][1]
            t_list = [i, t1, t2]
            time_list.append(t_list)
        else:
            logging.warning('TC' + str(i) + ' time stamps not expected:')
            print(msg_dict[i])
    return time_list


def ce_stats(ce_set, total_pkts):
    # Connection-event utilisation from the set of distinct CE counters seen.
    # Returns (num_ce, packets_per_ce, ce_active_rate_%). ce_active_rate is the
    # fraction of elapsed CEs (first..last) that actually carried Tx data, so a
    # value < 100% indicates skipped/empty connection events.
    vals = sorted(c for c in ce_set if c >= 0)
    if not vals:
        return 0, None, None
    num_ce = len(vals)
    span = vals[-1] - vals[0] + 1
    if span < num_ce:  # 16-bit counter wrapped within the window; fall back
        span = num_ce
    pkts_per_ce = round(total_pkts / num_ce, 2)
    ce_active_rate = round(100.0 * num_ce / span, 2)
    return num_ce, pkts_per_ce, ce_active_rate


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
    prev_state = -1 # 0: Tx; 1: Rx; -1: Initiated
    flag_tx_sent = False
    flag_ack_rcvd = None
    total_good_bytes = 0  # Total successfully transmitted data bytes
    total_bytes = 0  # Total transmitted data bytes (including re-tries)
    total_rtx_pkts = 0  # Number of retransmitted data packets
    total_ack_miss = 0  # Nubmer of retransmitted data packets due to ACK missed
    total_tx_pwr_list = []  # List of power for all Tx packets
    total_rx_pwr_list = []  # List of power for all Rx packets
    total_num_1mbps = 0  # Number of transmitted 1Mbps data packets
    total_num_2mbps = 0  # Number of transmitted 2Mbps data packets
    total_num_pkts = 0  # Number of transmitted packets
    flag_ack_sent = False
    total_ack_pkts = 0 # Number of ACK packets
    total_ack_dup = 0  # Number of duplicated ACK packets in the next CI
    total_rtx_acks = 0 # Number of retransmitted ACK packets
    total_ack_1mbps = 0 # Number of ACK packets using 1Mbps
    total_ack_2mbps = 0 # Number of ACK packets using 2Mbps
    crc_seen = 0  # in-window packets inspected
    crc_valid = 0  # in-window packets passing CRC
    ce_set = set()  # distinct connection-event counters carrying Tx data

    with open(log_file_path) as log_file:
        csv_reader = csv.reader(log_file, delimiter=',')
        logging.info("Processing for TC" + str(tc) + "...")

        # Read the 1st row (header row)
        header_row = next(csv_reader)
        idx_tx = header_row.index('Transmitter')
        idx_rx = header_row.index('Receiver')
        idx_time = header_row.index('Time')
        idx_ack = header_row.index('Reception')
        idx_sqn = header_row.index('SN')
        #idx_nsn = header_row.index('NESN')
        idx_payload = header_row.index('Payload') #('Data') 
        idx_pwr = header_row.index('RSSI')
        idx_rate = header_row.index('PHY')
        idx_crc = header_row.index('CRC')
        #idx_dretry = header_row.index('Data Retries')
        idx_app = header_row.index('Application')
        #idx_md = hearer_row.index('MD')
        idx_cnt = header_row.index('Connection Event Counter')

        pkt_start = 0
        pkt_end = 0
        # Process the remaining rows
        for row in csv_reader:
            if time_start <= float(row[idx_time]) <= time_end:
                data = row[idx_payload]
                payload_num = int(''.join(data.split('byte')[0].split("'"))) if data else 0
                phy_rate = row[idx_rate].split(' ')[1].split('M')[0].strip() if row[idx_rate] else -1
                pwr = float(row[idx_pwr].split('dBm')[0].strip()) if row[idx_pwr] else None
                crc = row[idx_crc]
                sn = int(row[idx_sqn]) if row[idx_sqn] else -1
                #nesn = int(row[idx_nsn]) if row[idx_nsn] else -1
                app = row[idx_app]
                ack_tag = row[idx_ack]
                
                raw_val = row[idx_cnt]
                try:
                    event_cnt = int(raw_val)
                except ValueError:
                    match = re.match(r"[\d'.,]+", raw_val)
                    event_cnt = int(match.group(0).replace("'", "").replace(",", "")) if match else -1

                crc_seen += 1
                if not is_crc_valid(crc):
                    continue
                crc_valid += 1

                # from tx_id to rx_id
                if tx_id in row[idx_tx] and rx_id in row[idx_rx]: 
                    total_num_pkts += 1
                    total_bytes += payload_num
                    if event_cnt >= 0:
                        ce_set.add(event_cnt)
                    if pwr is not None:
                        total_tx_pwr_list.append(pwr)
                    if phy_rate == '1':
                        total_num_1mbps += 1
                    elif phy_rate == '2':
                        total_num_2mbps += 1

                    if flag_tx_sent:
                        flag_tx_ack = ack_tag
                        if sn != prev_sn:
                            total_good_bytes += prev_tx_bytes
                        else:
                            total_rtx_pkts += 1
                            if flag_ack_rcvd != 'NAK':
                                total_ack_miss += 1
                        if flag_full_file:
                            pkt_end = float(row[idx_time])
                    else:
                        flag_tx_sent = True
                        if flag_full_file:
                            pkt_start = float(row[idx_time])
                            
                    
                    flag_ack_rcvd = None
                    prev_sn = sn
                    prev_tx_bytes = payload_num
                    prev_state = 0 # Tx packet done

                elif rx_id in row[idx_tx] and tx_id in row[idx_rx] and flag_tx_sent:  # Receiver response
                    if flag_tx_sent:
                        total_ack_pkts += 1
                        if pwr is not None:
                            total_rx_pwr_list.append(pwr)
                        flag_ack_rcvd = ack_tag
                        if phy_rate == '1':
                            total_ack_1mbps += 1
                        elif phy_rate == '2':
                            total_ack_2mbps += 1
                        if flag_ack_sent:
                            if sn == prev_ack_sn:
                                if prev_ci_num < event_cnt and prev_state == 1:
                                    total_ack_dup += 1
                                else:
                                    total_rtx_acks += 1
                        else:
                            flag_ack_sent = True
                        prev_ci_num = event_cnt
                        prev_ack_sn = sn
                        flag_tx_ack = None
                        prev_state = 1 # ACK packet done
                    else: 
                        logging.info('Need to wait for start from Tx...')

            elif float(row[idx_time]) > time_end:
                # Credit the final in-window packet if it was acknowledged.
                if flag_tx_sent and is_ack(flag_ack_rcvd):
                    total_good_bytes += prev_tx_bytes
                total_tput = total_bytes * 8 / 1000 / (time_end - time_start)
                total_gput = total_good_bytes * 8 / 1000 / (time_end - time_start)
                rtx_rate = 100. * total_rtx_pkts / total_num_pkts if total_num_pkts else None
                avg_tx_pwr = np.mean(total_tx_pwr_list) if total_tx_pwr_list else None
                avg_rx_pwr = np.mean(total_rx_pwr_list) if total_rx_pwr_list else None
                ack_rtx_rate = 100. * total_rtx_acks / total_ack_pkts if total_ack_pkts else None
                all_data[tc] = {}
                all_data[tc]['start_time'] = time_start
                all_data[tc]['end_time'] = time_end
                all_data[tc]['total_rtx_pkts'] = total_rtx_pkts
                all_data[tc]['total_ack_miss'] = total_ack_miss
                all_data[tc]['total_tput'] = total_tput
                all_data[tc]['rtx_rate'] = rtx_rate
                all_data[tc]['total_gput'] = total_gput
                all_data[tc]['avg_tx_pwr'] = avg_tx_pwr
                all_data[tc]['avg_rx_pwr'] = avg_rx_pwr
                all_data[tc]['total_num_1mbps'] = total_num_1mbps
                all_data[tc]['total_num_2mbps'] = total_num_2mbps
                all_data[tc]['total_num_pkts'] = total_num_pkts
                all_data[tc]['total_ack_pkts'] = total_ack_pkts
                all_data[tc]['ack_rtx_rate'] = ack_rtx_rate
                all_data[tc]['total_rtx_acks'] = total_rtx_acks
                all_data[tc]['total_ack_dup'] = total_ack_dup
                all_data[tc]['total_ack_1mbps'] = total_ack_1mbps
                all_data[tc]['total_ack_2mbps'] = total_ack_2mbps
                num_ce, pkts_per_ce, ce_active_rate = ce_stats(ce_set, total_num_pkts)
                all_data[tc]['num_ce'] = num_ce
                all_data[tc]['pkts_per_ce'] = pkts_per_ce
                all_data[tc]['ce_active_rate'] = ce_active_rate

                tc_idx += 1
                if tc_idx < len(test_time_list):
                    tc = test_time_list[tc_idx][0]
                    time_start = test_time_list[tc_idx][1]
                    time_end = test_time_list[tc_idx][2]
                    flag_tx_sent = False
                    flag_ack_rcvd = None
                    total_good_bytes = 0  # Total successfully transmitted data bytes
                    total_bytes = 0  # Total transmitted data bytes (including re-tries)
                    total_rtx_pkts = 0  # Number of retransmitted data packets
                    total_ack_miss = 0  # Nubmer of retransmitted data packets due to ACK missed
                    total_tx_pwr_list = []  # List of power for all Tx packets
                    total_rx_pwr_list = []  # List of power for all Rx packets
                    total_num_1mbps = 0  # Number of transmitted 1Mbps data packets
                    total_num_2mbps = 0  # Number of transmitted 2Mbps data packets
                    total_num_pkts = 0  # Number of transmitted CRC packets
                    flag_ack_sent = False
                    total_ack_pkts = 0  # Number of ACK packets
                    total_ack_dup = 0  # Number of duplicated ACK packets in the next CI
                    total_rtx_acks = 0 # Number of retransmitted ACK packets
                    total_ack_1mbps = 0 # Number of ACK packets using 1Mbps
                    total_ack_2mbps = 0 # Number of ACK packets using 2Mbps
                    ce_set = set()
                    
                    logging.info("Processing for TC" + str(tc) + "...")
                else:
                    break
    
    if flag_full_file:
        logging.info(f'pkt_start: {pkt_start}, pkt_end: {pkt_end}')
        # Credit the final packet if it was acknowledged.
        if flag_tx_sent and is_ack(flag_ack_rcvd):
            total_good_bytes += prev_tx_bytes
        duration = pkt_end - pkt_start
        total_tput = total_bytes * 8 / 1000 / duration if duration > 0 else None
        total_gput = total_good_bytes * 8 / 1000 / duration if duration > 0 else None
        rtx_rate = 100. * total_rtx_pkts / total_num_pkts if total_num_pkts else None
        avg_tx_pwr = np.mean(total_tx_pwr_list) if total_tx_pwr_list else None
        avg_rx_pwr = np.mean(total_rx_pwr_list) if total_rx_pwr_list else None
        ack_rtx_rate = 100. * total_rtx_acks / total_ack_pkts if total_ack_pkts else None
        all_data[tc] = {}
        all_data[tc]['start_time'] = pkt_start
        all_data[tc]['end_time'] = pkt_end
        all_data[tc]['total_rtx_pkts'] = total_rtx_pkts
        all_data[tc]['total_ack_miss'] = total_ack_miss
        all_data[tc]['total_tput'] = total_tput
        all_data[tc]['rtx_rate'] = rtx_rate
        all_data[tc]['total_gput'] = total_gput
        all_data[tc]['avg_tx_pwr'] = avg_tx_pwr
        all_data[tc]['avg_rx_pwr'] = avg_rx_pwr
        all_data[tc]['total_num_1mbps'] = total_num_1mbps
        all_data[tc]['total_num_2mbps'] = total_num_2mbps
        all_data[tc]['total_num_pkts'] = total_num_pkts
        all_data[tc]['total_ack_pkts'] = total_ack_pkts
        all_data[tc]['ack_rtx_rate'] = ack_rtx_rate
        all_data[tc]['total_rtx_acks'] = total_rtx_acks
        all_data[tc]['total_ack_dup'] = total_ack_dup
        all_data[tc]['total_ack_1mbps'] = total_ack_1mbps
        all_data[tc]['total_ack_2mbps'] = total_ack_2mbps              
        num_ce, pkts_per_ce, ce_active_rate = ce_stats(ce_set, total_num_pkts)
        all_data[tc]['num_ce'] = num_ce
        all_data[tc]['pkts_per_ce'] = pkts_per_ce
        all_data[tc]['ce_active_rate'] = ce_active_rate
        logging.info("Processing for TC" + str(tc) + "...")

    if crc_seen and not crc_valid:
        logging.warning(
            'No CRC-valid packets found in window. Check the CRC column tokens '
            '(expected one of %s).' % (CRC_VALID_TOKENS,)
        )

    return all_data


def save_data_frame(data_dict, excel_file_path):
    all_tc = []
    all_start_time = []
    all_end_time = []
    all_rtx_pkts = []
    all_ack_miss = []
    all_ack_miss_share = []
    all_total_tput = []
    all_rtx_rate = []
    all_total_gput = []
    all_tx_pwr = []
    all_rx_pwr = []
    all_num_1mbps = []
    all_num_2mbps = []
    all_num_pkts = []
    all_ack_pkts = []
    all_ack_dup = []
    all_ack_1mbps = []
    all_ack_2mbps = []
    all_ack_rtx_rate = []
    all_num_ce = []
    all_pkts_per_ce = []
    all_ce_active_rate = []
    for tc in data_dict:
        all_tc.append(tc)
        all_start_time.append(data_dict[tc]['start_time'])
        all_end_time.append(data_dict[tc]['end_time'])
        all_rtx_pkts.append(data_dict[tc]['total_rtx_pkts'])
        all_ack_miss.append(data_dict[tc]['total_ack_miss'])
        _rtx = data_dict[tc]['total_rtx_pkts']
        all_ack_miss_share.append(
            round(100. * data_dict[tc]['total_ack_miss'] / _rtx, 2) if _rtx else None
        )
        all_total_tput.append(data_dict[tc]['total_tput'])
        all_rtx_rate.append(data_dict[tc]['rtx_rate'])
        all_total_gput.append(data_dict[tc]['total_gput'])
        all_tx_pwr.append(data_dict[tc]['avg_tx_pwr'])
        all_rx_pwr.append(data_dict[tc]['avg_rx_pwr'])
        all_num_1mbps.append(data_dict[tc]['total_num_1mbps'])
        all_num_2mbps.append(data_dict[tc]['total_num_2mbps'])
        all_num_pkts.append(data_dict[tc]['total_num_pkts'])
        all_ack_pkts.append(data_dict[tc]['total_ack_pkts'])
        all_ack_dup.append(data_dict[tc]['total_ack_dup'])
        all_ack_1mbps.append(data_dict[tc]['total_ack_1mbps'])
        all_ack_2mbps.append(data_dict[tc]['total_ack_2mbps'])
        all_ack_rtx_rate.append(data_dict[tc]['ack_rtx_rate'])
        all_num_ce.append(data_dict[tc]['num_ce'])
        all_pkts_per_ce.append(data_dict[tc]['pkts_per_ce'])
        all_ce_active_rate.append(data_dict[tc]['ce_active_rate'])

    all_data = {'Test case': all_tc, 'Start time (s)': all_start_time, 'End time (s)': all_end_time,
                '# of LE 1M packets': all_num_1mbps, '# of LE 2M packets': all_num_2mbps, 
                'Total # of packets': all_num_pkts, 'Total retries': all_rtx_pkts,
                'Total retries due to ACK missed': all_ack_miss,
                'ACK-miss share (%)': all_ack_miss_share,
                '# of connection events': all_num_ce, 'Packets per CE': all_pkts_per_ce,
                'CE active rate (%)': all_ce_active_rate,
                'Raw throughput (kbps)': all_total_tput,
                'Goodput (kbps)': all_total_gput, 'Retry rate (%)': all_rtx_rate,
                '# of 1M ACKs': all_ack_1mbps, '# of 2M ACKs': all_ack_2mbps,
                'Total # of ACKs': all_ack_pkts, 'Total # of ACKs dup': all_ack_dup, 'Total ACK retry rate (%)': all_ack_rtx_rate,
                'Avg Tx packets power (dBm)': all_tx_pwr, 'Avg Rx packets power (dBm)': all_rx_pwr}

    writer = pd.ExcelWriter(excel_file_path, engine="xlsxwriter")
    df = pd.DataFrame({k: pd.Series(v) for k, v in all_data.items()})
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
        all_stats = get_stats(time_list)
    else:
        all_stats = get_stats([])

    return all_stats


if __name__ == '__main__':
    all_result = {}
    if os.path.basename(log_file_path).split('.')[-1] != 'csv':
        logging.error('Input data sniffer log file is not a csv file!')
        exit()
    elif msg_file_path != None and os.path.basename(msg_file_path).split('.')[-1] != 'csv':
        logging.error('Input message sniffer log file is not a csv file!')
        exit()
    else:
        if msg_file_path != None:
            logging.info('Processing data and message sniffer log files...')
        else:
            logging.info('Processing data sniffer log file only...')
        all_result = main()
        save_data_frame(all_result, output_file_path)
        #print(all_result)

#         att_list = sorted(list(all_result.keys()))
#         sorted_result_dict = {'ATT' + str(i): all_result[i] for i in att_list}
