# For BT Sniffer logs post-processing, v5
# Example usage: python3 sniffer_logs_proc.py -d <data_csv_file_path> -m <msg_csv_file_path> -o <result_output_path>
# v5 logic to determine reTx/effective payload:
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

# Device role is matched as a substring of the Transmitter/Receiver field, which in
# the Ellisys export is prefixed with "Central:"/"Peripheral:". Override with -c/-p.

# eSCO params from Ellisys log LMP eSCO Link packet
slot_time = 0.625 # [ms]
# The interval between the start of consecutive eSCO intervals, where an eSCO packet can be sent.
TeSCO = 7.5 # [ms] 12 slots
# The window during which the master can transmit an eSCO packet after the start of the eSCO interval.
WeSCO = 2.5 # [ms] 4 slot
# The delay between the start of the eSCO packet sent by the master and the expected acknowledgment or response from the slave.
DeSCO = 1.25 # [ms] 2 slots


logging.basicConfig(level=logging.INFO)
parser = argparse.ArgumentParser()
parser.add_argument('-d', help='Data sniffer log csv file path')
parser.add_argument('-m', help='Message sniffer log csv file path')
parser.add_argument('-o', help='Output file path')
parser.add_argument('-c', default='Central',
                    help='Central device ID (substring match). Default: Central')
parser.add_argument('-p', default='Peripheral',
                    help='Peripheral device ID (substring match). Default: Peripheral')
args = parser.parse_args(sys.argv[1:])

print('')
log_file_path = args.d
if log_file_path is None:
    logging.error('Missing data sniffer log csv file path!')
    exit()

msg_file_path = args.m
if msg_file_path is None:
    logging.error('Missing message sniffer log csv file path!')
    exit()

output_file_path = args.o
if output_file_path is None:
    output_file_path = './summary_sniffer.xlsx'

central_id = args.c
periph_id = args.p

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
                #tc = int(item.split('_')[0].split('TC')[1])
                tc = int(item.split('_')[0].split('n')[1]) # for GTK
                #tc = int(item.split('_')[1]) # for onsite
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


def get_stats(test_time_list):
    tc_idx = 0
    tc = test_time_list[tc_idx][0]
    time_start = test_time_list[tc_idx][1]
    time_end = test_time_list[tc_idx][2]

    all_data = {}
    # Central to Peripheral
    total_num_pkts_c2p = 0    # Number of transmitted data packets from central to peripheral
    total_rtx_pkts_c2p = 0    # Number of retransmitted data packets from central to peripheral
    total_err_pkts_c2p = 0     # Number of retransmitted data packets even with ACK seen by sniffer
    total_good_bytes_c2p = 0  # Total successfully transmitted data bytes from central to peripheral
    total_bytes_c2p = 0       # Total transmitted data bytes (including re-tries) from central to peripheral
    total_central_pwr_list = []   # List of power for all data packets from central to peripheral
    total_num_1mbps_c2p = 0   # Number of transmitted 1Mbps data packets from central to peripheral
    total_num_2mbps_c2p = 0   # Number of transmitted 2Mbps data packets from central to peripheral
    total_num_3mbps_c2p = 0   # Number of transmitted 3Mbps data packets from central to peripheral
    ## Peripheral to Central
    total_num_pkts_p2c = 0    # Number of transmitted data packets from pheripheral to central
    total_rtx_pkts_p2c = 0    # Number of retransmitted data packets from pheripheral to central
    total_err_pkts_p2c = 0     # Number of retransmitted data packets even with ACK seen by sniffer from peripheral to central
    total_good_bytes_p2c = 0  # Total successfully transmitted data bytes from peripheral to central
    total_bytes_p2c = 0       # Total transmitted data bytes (including re-tries) from peripheral to central
    total_periph_pwr_list = []   # List of power for all data packets from pheripheral to central
    total_num_1mbps_p2c = 0  # Number of transmitted 1Mbps data packets from pheripheral to central
    total_num_2mbps_p2c = 0  # Number of transmitted 2Mbps data packets from pheripheral to central
    total_num_3mbps_p2c = 0  # Number of transmitted 3Mbps data packets from pheripheral to central
    ## 
    central_num = 0
    central_ack = None
    prev_central_bytes = 0
    prev_central_crc = None
    periph_num = 0
    periph_ack = None
    prev_periph_bytes = 0
    prev_periph_crc = None
    ## 

    with open(log_file_path) as log_file:
        csv_reader = csv.reader(log_file, delimiter=',')
        logging.info("Processing for TC" + str(tc) + "...")

        header_row = next(csv_reader) # Read the first row (header or first line)
        idx_tx = header_row.index('Transmitter')
        idx_rx = header_row.index('Receiver')
        idx_time = header_row.index('Time')
        idx_ack = header_row.index('ARQN')
        #idx_sqn = header_row.index('SEQN') # No need in eSCO
        idx_payload = header_row.index('User Payload')
        # idx_payload = header_row.index('Payload')  # Use when data not decrypted
        idx_pwr = header_row.index('RSSI')
        idx_rate = header_row.index('Payload Bit Rate')
        idx_crc = header_row.index('CRC')
        idx_ptype = header_row.index('Logical Packet Type')
        idx_app = header_row.index('Application')
        idx_dretry = header_row.index('Data Retries')
        idx_status = header_row.index('Status')

        # Process remaining rows
        for row in csv_reader:
            if time_start <= float(row[idx_time]) <= time_end:
                if row[idx_app] == 'SCO':
                    data = row[idx_payload]
                    payload_bytes = int(''.join(data.split('byte')[0].split("'"))) if data else 0

                    phy_rate = row[idx_rate].split('Mbps')[0].strip()
                    pwr = float(row[idx_pwr].split('dBm')[0].strip()) if row[idx_pwr] else None
                    ack_tag = row[idx_ack]
                    crc = row[idx_crc]
                    pkt_type = row[idx_ptype]
                    rtx_num = int(row[idx_dretry]) if row[idx_dretry] else 0
                    status = row[idx_status]
                    # from central to pheripheral
                    if central_id in row[idx_tx] and periph_id in row[idx_rx]:  
                        if central_num == 0 and periph_num == 0:
                            logging.info('eSCO parsing begins with Central Tx ...')
                            
                        central_num += 1
                        if pwr is not None:
                            total_central_pwr_list.append(pwr)
                        total_num_pkts_c2p += 1
                        total_rtx_pkts_c2p += rtx_num
                        total_bytes_c2p += (1 + rtx_num) * payload_bytes
                        if phy_rate == '1':
                            total_num_1mbps_c2p += 1
                        elif phy_rate == '2':
                            total_num_2mbps_c2p += 1
                        elif phy_rate == '3':
                            total_num_3mbps_c2p += 1

                        if central_num > 1:
                            central_ack = ack_tag
                            if status == 'OK' and periph_ack == 'ACK' and prev_central_crc == 'Valid':
                                total_good_bytes_c2p += prev_central_bytes
                            else:
                                total_err_pkts_c2p += 1
                            
                        prev_central_bytes = payload_bytes
                        prev_central_crc = crc 
                    # from pheripheral to central
                    elif periph_id in row[idx_tx] and central_id in row[idx_rx]:  
                        if central_num == 0:
                            periph_num = 0
                            logging.info('Need to find the beginning of eSCO window. Skipping the P2C ...')
                            continue
                        periph_num += 1

                        if pwr is not None:
                            total_periph_pwr_list.append(pwr)
                        total_num_pkts_p2c += 1
                        total_rtx_pkts_p2c += rtx_num
                        total_bytes_p2c += (1 + rtx_num) * payload_bytes
                        if phy_rate == '1':
                            total_num_1mbps_p2c += 1
                        elif phy_rate == '2':
                            total_num_2mbps_p2c += 1
                        elif phy_rate == '3':
                            total_num_3mbps_p2c += 1

                        if periph_num > 1:
                            if status == 'OK' and central_ack == 'ACK' and prev_periph_crc == 'Valid':
                                total_good_bytes_p2c += prev_periph_bytes
                            else:
                                total_err_pkts_p2c += 1
                            
                        periph_ack = ack_tag
                        prev_periph_bytes = payload_bytes
                        prev_periph_crc = crc
                    else:
                        logging.info(f'Tx and Rx ID are not matched! \n{row}')
            elif float(row[idx_time]) > time_end:
                total_tput_c2p = total_bytes_c2p * 8 / 1000 / (time_end - time_start)
                total_gput_c2p = total_good_bytes_c2p * 8 / 1000 / (time_end - time_start)
                per_c2p = 100. * total_err_pkts_c2p / total_num_pkts_c2p if total_num_pkts_c2p else None
                rtx_rate_c2p = 100. * total_rtx_pkts_c2p / (total_rtx_pkts_c2p + total_num_pkts_c2p) if total_num_pkts_c2p else None
                avg_central_pwr = np.mean(total_central_pwr_list) if total_central_pwr_list else None
                ## Rx
                total_tput_p2c = total_bytes_p2c * 8 / 1000 / (time_end - time_start)
                total_gput_p2c = total_good_bytes_p2c * 8 / 1000 / (time_end - time_start)
                per_p2c = 100. * total_err_pkts_p2c / total_num_pkts_p2c if total_num_pkts_p2c else None
                rtx_rate_p2c = 100. * total_rtx_pkts_p2c / (total_rtx_pkts_p2c + total_num_pkts_p2c) if total_num_pkts_p2c else None
                avg_periph_pwr = np.mean(total_periph_pwr_list) if total_periph_pwr_list else None

                all_data[tc] = {}
                all_data[tc]['start_time'] = time_start
                all_data[tc]['end_time'] = time_end
                all_data[tc]['total_num_pkts_c2p'] = total_num_pkts_c2p
                all_data[tc]['total_rtx_pkts_c2p'] = total_rtx_pkts_c2p
                all_data[tc]['total_tput_c2p'] = total_tput_c2p
                all_data[tc]['per_c2p'] = per_c2p
                all_data[tc]['rtx_rate_c2p'] = rtx_rate_c2p
                all_data[tc]['total_gput_c2p'] = total_gput_c2p
                all_data[tc]['avg_central_pwr'] = avg_central_pwr
                all_data[tc]['total_num_1mbps_c2p'] = total_num_1mbps_c2p
                all_data[tc]['total_num_2mbps_c2p'] = total_num_2mbps_c2p
                all_data[tc]['total_num_3mbps_c2p'] = total_num_3mbps_c2p
                all_data[tc]['total_err_pkts_c2p'] = total_err_pkts_c2p
                ## Rx
                all_data[tc]['total_num_pkts_p2c'] = total_num_pkts_p2c
                all_data[tc]['total_rtx_pkts_p2c'] = total_rtx_pkts_p2c
                all_data[tc]['total_tput_p2c'] = total_tput_p2c
                all_data[tc]['per_p2c'] = per_p2c
                all_data[tc]['rtx_rate_p2c'] = rtx_rate_p2c
                all_data[tc]['total_gput_p2c'] = total_gput_p2c
                all_data[tc]['avg_periph_pwr'] = avg_periph_pwr
                all_data[tc]['total_num_1mbps_p2c'] = total_num_1mbps_p2c
                all_data[tc]['total_num_2mbps_p2c'] = total_num_2mbps_p2c
                all_data[tc]['total_num_3mbps_p2c'] = total_num_3mbps_p2c
                all_data[tc]['total_err_pkts_p2c'] = total_err_pkts_p2c

                tc_idx += 1
                if tc_idx < len(test_time_list):
                    tc = test_time_list[tc_idx][0]
                    time_start = test_time_list[tc_idx][1]
                    time_end = test_time_list[tc_idx][2]
                    # Central to Peripheral
                    total_num_pkts_c2p = 0    # Number of transmitted data packets from central to peripheral
                    total_rtx_pkts_c2p = 0    # Number of retransmitted data packets from central to peripheral
                    total_err_pkts_c2p = 0    # Number of failed data packets from central to peripheral
                    total_good_bytes_c2p = 0  # Total successfully transmitted data bytes from central to peripheral
                    total_bytes_c2p = 0       # Total transmitted data bytes (including re-tries) from central to peripheral
                    total_central_pwr_list = []   # List of power for all data packets from central to peripheral
                    total_num_1mbps_c2p = 0   # Number of transmitted 1Mbps data packets from central to peripheral
                    total_num_2mbps_c2p = 0   # Number of transmitted 2Mbps data packets from central to peripheral
                    total_num_3mbps_c2p = 0   # Number of transmitted 3Mbps data packets from central to peripheral
                    central_num = 0
                    central_ack = None
                    prev_central_bytes = 0
                    prev_central_crc = None
                    # Peripheral to Central
                    total_num_pkts_p2c = 0    # Number of transmitted data packets from pheripheral to central
                    total_rtx_pkts_p2c = 0    # Number of retransmitted data packets from pheripheral to central
                    total_err_pkts_p2c = 0     # Number of failed data packets from peripheral to central
                    total_good_bytes_p2c = 0  # Total successfully transmitted data bytes from peripheral to central
                    total_bytes_p2c = 0       # Total transmitted data bytes (including re-tries) from peripheral to central
                    total_periph_pwr_list = []   # List of power for all data packets from pheripheral to central
                    total_num_1mbps_p2c = 0  # Number of transmitted 1Mbps data packets from pheripheral to central
                    total_num_2mbps_p2c = 0  # Number of transmitted 2Mbps data packets from pheripheral to central
                    total_num_3mbps_p2c = 0  # Number of transmitted 3Mbps data packets from pheripheral to central
                    periph_num = 0
                    periph_ack = None
                    prev_periph_bytes = 0
                    prev_periph_crc = None

                    logging.info("Processing for TC" + str(tc) + "...")
                else:
                    break

    return all_data


def save_data_frame(data_dict, excel_file_path):
    all_tc = []
    all_start_time = []
    all_end_time = []
    ## Central
    all_num_pkt_c2p = []
    all_rtx_pkts_c2p = []
    all_tput_c2p = []
    all_per_c2p = []
    all_rtx_rate_c2p = []
    all_gput_c2p = []
    all_central_pwr = []
    all_num_1mbps_c2p = []
    all_num_2mbps_c2p = []
    all_num_3mbps_c2p = []
    all_rtx_ack_c2p = []
    ## Peripher
    all_num_pkt_p2c = []
    all_rtx_pkts_p2c = []
    all_tput_p2c = []
    all_per_p2c = []
    all_rtx_rate_p2c = []
    all_gput_p2c = []
    all_periph_pwr = []
    all_num_1mbps_p2c = []
    all_num_2mbps_p2c = []
    all_num_3mbps_p2c = []
    all_rtx_ack_p2c = []

    for tc in data_dict:
        all_tc.append(tc)
        all_start_time.append(data_dict[tc]['start_time'])
        all_end_time.append(data_dict[tc]['end_time'])
        all_num_pkt_c2p.append(data_dict[tc]['total_num_pkts_c2p'])
        all_rtx_pkts_c2p.append(data_dict[tc]['total_rtx_pkts_c2p'])
        all_tput_c2p.append(data_dict[tc]['total_tput_c2p'])
        all_per_c2p.append(data_dict[tc]['per_c2p'])
        all_rtx_rate_c2p.append(data_dict[tc]['rtx_rate_c2p'])
        all_gput_c2p.append(data_dict[tc]['total_gput_c2p'])
        all_central_pwr.append(data_dict[tc]['avg_central_pwr'])
        all_num_1mbps_c2p.append(data_dict[tc]['total_num_1mbps_c2p'])
        all_num_2mbps_c2p.append(data_dict[tc]['total_num_2mbps_c2p'])
        all_num_3mbps_c2p.append(data_dict[tc]['total_num_3mbps_c2p'])
        all_rtx_ack_c2p.append(data_dict[tc]['total_err_pkts_c2p'])
        ##
        all_num_pkt_p2c.append(data_dict[tc]['total_num_pkts_p2c'])
        all_rtx_pkts_p2c.append(data_dict[tc]['total_rtx_pkts_p2c'])
        all_tput_p2c.append(data_dict[tc]['total_tput_p2c'])
        all_per_p2c.append(data_dict[tc]['per_p2c'])
        all_rtx_rate_p2c.append(data_dict[tc]['rtx_rate_p2c'])
        all_gput_p2c.append(data_dict[tc]['total_gput_p2c'])
        all_periph_pwr.append(data_dict[tc]['avg_periph_pwr'])
        all_num_1mbps_p2c.append(data_dict[tc]['total_num_1mbps_p2c'])
        all_num_2mbps_p2c.append(data_dict[tc]['total_num_2mbps_p2c'])
        all_num_3mbps_p2c.append(data_dict[tc]['total_num_3mbps_p2c'])
        all_rtx_ack_p2c.append(data_dict[tc]['total_err_pkts_p2c'])

    all_data = {'Test case': all_tc, 'Start time (s)': all_start_time, 'End time (s)': all_end_time,
                'Total # of data packets C2P': all_num_pkt_c2p, '# of BDR packets C2P': all_num_1mbps_c2p,
                '# of EDR2 packets C2P': all_num_2mbps_c2p, '# of EDR3 packets C2P': all_num_3mbps_c2p, 
                '# of Retries C2P': all_rtx_pkts_c2p, '# of Retries w/ ACK from Central': all_rtx_ack_c2p, 
                'Raw throughput C2P (kbps)': all_tput_c2p, 'Goodput C2P (kbps)': all_gput_c2p, 
                'PER C2P (%)': all_per_c2p, 'Retry rate C2P (%)': all_rtx_rate_c2p,
                'Avg Central data packets power (dBm)': all_central_pwr,
                ## 
                'Total # of data packets P2C': all_num_pkt_p2c, '# of BDR packets P2C': all_num_1mbps_p2c,
                '# of EDR2 packets P2C': all_num_2mbps_p2c, '# of EDR3 packets P2C': all_num_3mbps_p2c, 
                '# of Retries P2C': all_rtx_pkts_p2c, '# of Retries w/ ACK P2C': all_rtx_ack_p2c, 
                'Raw throughput P2C (kbps)': all_tput_p2c, 'Goodput P2C (kbps)': all_gput_p2c, 
                'PER P2C (%)': all_per_p2c, 'Retry rate P2C (%)': all_rtx_rate_p2c,
                'Avg Periph data packets power (dBm)': all_periph_pwr}

    writer = pd.ExcelWriter(excel_file_path, engine="xlsxwriter")
    df = pd.DataFrame({k: pd.Series(v) for k, v in all_data.items()})
    df.to_excel(writer, sheet_name='Sheet1', index=False, startrow=0, startcol=0)

    worksheet = writer.sheets['Sheet1']
    for i, col in enumerate(df.columns):
        width = max(df[col].apply(lambda x: len(str(x))).max(), len(col))
        worksheet.set_column(i, i, width)
    writer.close()


def main():
    msg_dict = read_msg_log()
    time_list = generate_test_time_list(msg_dict)
    all_stats = get_stats(time_list)

    return all_stats


if __name__ == '__main__':
    all_result = {}
    if os.path.basename(log_file_path).split('.')[-1] != 'csv':
        logging.error('Input data sniffer log file is not a csv file!')
        exit()
    elif os.path.basename(msg_file_path).split('.')[-1] != 'csv':
        logging.error('Input message sniffer log file is not a csv file!')
        exit()
    else:
        logging.info('Processing data and message sniffer log files...')
        all_result = main()
        save_data_frame(all_result, output_file_path)

#         att_list = sorted(list(all_result.keys()))
#         sorted_result_dict = {'ATT' + str(i): all_result[i] for i in att_list}
