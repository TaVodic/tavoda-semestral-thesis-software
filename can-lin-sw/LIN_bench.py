"""LIN benchmark: STM32 master, VN1630 responder, ST-LINK VCP control.

Run LIN.py to find the Vector channel index, then use:
python LIN_bench.py --port COM7 --channel 2

TX/RX commands refer to the MCU, as in CAN_bench.py. Both directions use
eight data bytes: uint32 sequence (little endian), then bytes 4, 5, 6, 7.
PC_TO_MCU cycles IDs 0x20..0x2F and sequence values 0..15. The VN1630
stores all sixteen responses before the run and answers in hardware.
MCU_TO_PC uses ID 0x12 and an increasing 32-bit sequence value.
Frames run back-to-back at 20 kbit/s. The MCU timer measures the achieved
payload throughput, including header, checksum, and software timing overhead.
"""

import argparse
import ctypes
import json
import struct
import time
from datetime import datetime
from pathlib import Path
from statistics import mean

import pyvxlapi as xl
import serial

BAUDRATE = 20_000
SERIAL_BAUDRATE = 115_200
# This allowance sets receive deadlines and run limits; the MCU controls pacing.
FRAME_TIME_BUDGET_US = 10_000
FRAME_COUNT = 1000
REPEAT_COUNT = 1
PAYLOAD_SIZE = 8
MCU_TX_ID = 0x12
MCU_RX_ID_BASE = 0x20
RX_RESPONSE_COUNT = 16
COMMAND_TIMEOUT_SECONDS = 2.0
IDLE_TIMEOUT_SECONDS = 1.0

CMD_ARM_RX = 0x01
CMD_START_TX = 0x02
CMD_GET_RESULT = 0x03
CMD_RESET = 0x04
RSP_READY = 0x80
RSP_RESULT = 0x81
RSP_ERROR = 0xFF

# These layouts and command values match CAN_bench.py.
CONTROL_MESSAGE = struct.Struct("<BI")
RESULT_MESSAGE = struct.Struct("<B5I3x")
DATA_PATTERN = bytes(range(4, PAYLOAD_SIZE))


def check_status(status, operation):
    if status != xl.XL_SUCCESS:
        raise RuntimeError(f"{operation} failed with Vector status {status}.")


def create_payload(sequence):
    return sequence.to_bytes(4, byteorder="little") + DATA_PATTERN


class VectorLin:
    """Small wrapper around the LIN functions exposed by pyvxlapi."""

    def __init__(self):
        self.port = xl.XLportHandle(xl.XL_INVALID_PORTHANDLE)
        self.mask = 0
        self.driver_open = False
        self.active = False

    def open(self, channel_index):
        check_status(xl.xlOpenDriver(), "Opening Vector driver")
        self.driver_open = True
        config = xl.XLdriverConfig()
        check_status(xl.xlGetDriverConfig(ctypes.byref(config)), "Reading Vector channels")

        if channel_index < 0 or channel_index >= config.channelCount:
            raise RuntimeError("Vector channel index is unavailable. Run LIN.py to list channels.")
        channel = config.channel[channel_index]
        if not channel.channelBusCapabilities & xl.XL_BUS_COMPATIBLE_LIN:
            raise RuntimeError("Selected Vector channel does not support LIN.")
        self.mask = channel.channelMask
        print(f"Vector channel {channel_index}: {channel.name.decode(errors='replace')}")

        permission = xl.XLaccess(self.mask)
        check_status(xl.xlOpenPort(ctypes.byref(self.port), b"LIN_bench", self.mask, ctypes.byref(permission), 4096, xl.XL_INTERFACE_VERSION_V3, xl.XL_BUS_TYPE_LIN), "Opening LIN port")
        if permission.value != self.mask:
            raise RuntimeError("LIN initialization access is unavailable. Close other applications using this channel.")

        parameters = xl.XLlinStatPar()
        parameters.LINMode = xl.XL_LIN_SLAVE
        parameters.baudrate = BAUDRATE
        parameters.LINVersion = xl.XL_LIN_VERSION_2_0
        check_status(xl.xlLinSetChannelParams(self.port, self.mask, parameters), "Configuring LIN responder")

        # The master sends six-bit IDs; Vector handles PID parity and checksum.
        lengths = bytearray([xl.XL_LIN_UNDEFINED_DLC] * 64)
        lengths[MCU_TX_ID] = PAYLOAD_SIZE
        for index in range(RX_RESPONSE_COUNT):
            lengths[MCU_RX_ID_BASE + index] = PAYLOAD_SIZE
        check_status(xl.xlLinSetDLC(self.port, self.mask, bytes(lengths)), "Setting LIN data lengths")

        checksums = bytearray([xl.XL_LIN_CHECKSUM_CLASSIC] * 64)
        checksums[MCU_TX_ID] = xl.XL_LIN_CHECKSUM_ENHANCED
        for index in range(RX_RESPONSE_COUNT):
            checksums[MCU_RX_ID_BASE + index] = xl.XL_LIN_CHECKSUM_ENHANCED
        check_status(xl.xlLinSetChecksum(self.port, self.mask, bytes(checksums)), "Setting enhanced checksum")
        check_status(xl.xlLinSwitchSlave(self.port, self.mask, MCU_TX_ID, xl.XL_LIN_SLAVE_OFF), "Selecting the MCU as publisher")
        self.preload_responses()
        self.enable_response(False)

        check_status(xl.xlActivateChannel(self.port, self.mask, xl.XL_BUS_TYPE_LIN, xl.XL_ACTIVATE_RESET_CLOCK), "Activating LIN responder")
        self.active = True

    def preload_responses(self):
        # Each LIN ID has a fixed response, so the hardware can answer every slot.
        for index in range(RX_RESPONSE_COUNT):
            identifier = MCU_RX_ID_BASE + index
            check_status(xl.xlLinSetSlave(self.port, self.mask, identifier, create_payload(index), PAYLOAD_SIZE, xl.XL_LIN_CALC_CHECKSUM_ENHANCED), "Preloading LIN response")

    def enable_response(self, enabled):
        mode = xl.XL_LIN_SLAVE_OFF
        if enabled:
            mode = xl.XL_LIN_SLAVE_ON
        for index in range(RX_RESPONSE_COUNT):
            check_status(xl.xlLinSwitchSlave(self.port, self.mask, MCU_RX_ID_BASE + index, mode), "Switching LIN response")

    def flush(self):
        check_status(xl.xlFlushReceiveQueue(self.port), "Clearing Vector receive queue")

    def read(self):
        event = xl.XLevent()
        count = ctypes.c_uint(1)
        status = xl.xlReceive(self.port, ctypes.byref(count), ctypes.byref(event))
        if status == xl.XL_ERR_QUEUE_IS_EMPTY:
            return None
        check_status(status, "Receiving LIN event")
        if count.value == 0:
            return None
        return event

    def close(self):
        # Release every acquired resource, including after partial initialization.
        if self.active:
            xl.xlDeactivateChannel(self.port, self.mask)
            self.active = False
        if self.port.value != xl.XL_INVALID_PORTHANDLE:
            xl.xlClosePort(self.port)
            self.port = xl.XLportHandle(xl.XL_INVALID_PORTHANDLE)
        if self.driver_open:
            xl.xlCloseDriver()
            self.driver_open = False


def receive_exact(connection, length):
    """Assemble a binary response across any number of serial reads."""
    data = bytearray()
    deadline = time.monotonic() + COMMAND_TIMEOUT_SECONDS
    while len(data) < length:
        if time.monotonic() >= deadline:
            raise RuntimeError(f"VCP response timeout: received {len(data)} of {length} bytes.")
        data.extend(connection.read(length - len(data)))
    return bytes(data)


def send_command(connection, command, argument=0, expected_response=RSP_READY):
    """Exchange the same command payloads used by the CAN benchmark."""
    request = CONTROL_MESSAGE.pack(command, argument)
    if connection.write(request) != len(request):
        raise RuntimeError("Incomplete VCP command write.")

    # Read the code first because an ERROR is shorter than a RESULT.
    code = receive_exact(connection, 1)[0]
    if code == RSP_ERROR:
        error_code = int.from_bytes(receive_exact(connection, 4), byteorder="little")
        raise RuntimeError(f"MCU rejected command 0x{command:02X}: error code {error_code}.")
    if code != expected_response:
        raise RuntimeError(f"Unexpected VCP response 0x{code:02X}. Check the LIN firmware selection and close serial terminals.")

    length = CONTROL_MESSAGE.size
    if code == RSP_RESULT:
        length = RESULT_MESSAGE.size
    payload = bytes([code]) + receive_exact(connection, length - 1)
    if code == RSP_READY:
        _, value = CONTROL_MESSAGE.unpack(payload)
        if value != argument:
            raise RuntimeError(f"MCU accepted argument {value}, expected {argument}.")
    return payload


def get_result(connection):
    payload = send_command(connection, CMD_GET_RESULT, expected_response=RSP_RESULT)
    _, frames, elapsed_us, sequence_errors, data_errors, error_flags = RESULT_MESSAGE.unpack(payload)
    return {"mcu_frame_count": frames, "mcu_elapsed_us": elapsed_us, "mcu_sequence_errors": sequence_errors, "mcu_data_errors": data_errors, "mcu_error_flags": error_flags}


def receive_burst(vector, direction, frame_count):
    """Verify VN1630 RX events or its completed responder transmissions."""
    transmitting = False
    if direction == "PC_TO_MCU":
        transmitting = True

    received = 0
    first_timestamp = 0
    last_timestamp = 0
    now = time.monotonic()
    idle_deadline = now + IDLE_TIMEOUT_SECONDS
    total_deadline = now + frame_count * FRAME_TIME_BUDGET_US / 1_000_000 + 5.0

    while received < frame_count:
        now = time.monotonic()
        if now >= total_deadline or now >= idle_deadline:
            raise RuntimeError(f"LIN reception timed out after {received} of {frame_count} frames.")

        # The hardware answers independently while Python drains its event queue.
        event = vector.read()
        if event is None:
            time.sleep(0.001)
            continue
        if event.flags & xl.XL_EVENT_FLAG_OVERRUN:
            raise RuntimeError("Vector receive queue overrun.")
        if event.tag in (xl.XL_LIN_ERRMSG, xl.XL_LIN_SYNCERR, xl.XL_LIN_NOANS):
            raise RuntimeError(f"Vector LIN bus error: event tag {event.tag}.")
        if event.tag != xl.XL_LIN_MSG:
            continue

        message = event.tagData.linMsgApi.linMsg
        expected_sequence = received
        identifier = MCU_TX_ID
        if transmitting:
            if message.id < MCU_RX_ID_BASE or message.id >= MCU_RX_ID_BASE + RX_RESPONSE_COUNT:
                continue
            expected_sequence = received % RX_RESPONSE_COUNT
            identifier = MCU_RX_ID_BASE + expected_sequence
        else:
            if message.id != MCU_TX_ID:
                continue
        if message.id != identifier:
            raise RuntimeError(f"LIN ID sequence error in frame {received}: expected 0x{identifier:02X}, received 0x{message.id:02X}.")
        if message.flags & xl.XL_LIN_MSGFLAG_CRCERROR:
            raise RuntimeError("Vector detected a LIN checksum error.")
        was_transmitted = bool(message.flags & xl.XL_LIN_MSGFLAG_TX)
        if was_transmitted != transmitting:
            raise RuntimeError("Unexpected LIN publisher. Check that the VN1630 is configured as a responder.")
        if message.dlc != PAYLOAD_SIZE:
            raise RuntimeError(f"Expected {PAYLOAD_SIZE} LIN data bytes, received {message.dlc}.")

        data = bytes(message.data)
        sequence = int.from_bytes(data[:4], byteorder="little")
        if sequence != expected_sequence:
            raise RuntimeError(f"Sequence error in frame {received}: expected {expected_sequence}, received {sequence}.")
        if data[4:] != DATA_PATTERN:
            raise RuntimeError(f"Data pattern error in frame {sequence}.")

        if received == 0:
            first_timestamp = event.timeStamp
        last_timestamp = event.timeStamp
        received += 1
        idle_deadline = time.monotonic() + IDLE_TIMEOUT_SECONDS

    # Vector event timestamps use nanoseconds, independent of Python scheduling.
    return {"pc_verified_frames": received, "pc_elapsed_us": (last_timestamp - first_timestamp) / 1000}


def print_result(result, expected_count):
    print(f"MCU frames: {result['mcu_frame_count']:,}; elapsed: {result['mcu_elapsed_us']:,} us")
    print(f"Sequence errors: {result['mcu_sequence_errors']}; data errors: {result['mcu_data_errors']}; flags: 0x{result['mcu_error_flags']:08X}")
    if result["mcu_frame_count"] != expected_count or result["mcu_elapsed_us"] == 0 or result["mcu_sequence_errors"] != 0 or result["mcu_data_errors"] != 0 or result["mcu_error_flags"] != 0:
        raise RuntimeError("Benchmark failed its MCU frame-count, integrity, or timing checks.")

    # First-to-last completion timing spans frame_count - 1 intervals.
    intervals = expected_count - 1
    rate = intervals * 1_000_000 / result["mcu_elapsed_us"]
    result["frames_per_second"] = rate
    result["payload_kbytes_per_second"] = rate * PAYLOAD_SIZE / 1000
    result["payload_mbits_per_second"] = rate * PAYLOAD_SIZE * 8 / 1_000_000
    print(f"Frame rate: {rate:.2f} frames/s; LIN payload: {rate * PAYLOAD_SIZE * 8 / 1000:.3f} kbit/s")


def save_result(path, configuration, direction, run_number, status, result, error=""):
    if path.exists():
        report = json.loads(path.read_text(encoding="utf-8"))
    else:
        report = {"configuration": configuration, "runs": []}
    entry = {"timestamp": datetime.now().astimezone().isoformat(timespec="seconds"), "direction": direction, "run": run_number, "status": status, "error": error, "measurements": result}
    report["runs"].append(entry)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, indent=4, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def run_test(connection, vector, path, configuration, direction, run_number):
    result = {}
    started = False
    print(f"\n--- {direction}: run {run_number}/{REPEAT_COUNT} ---")
    try:
        send_command(connection, CMD_RESET)
        vector.enable_response(False)
        if direction == "PC_TO_MCU":
            vector.enable_response(True)
        vector.flush()

        command = CMD_START_TX
        if direction == "PC_TO_MCU":
            command = CMD_ARM_RX
        send_command(connection, command, FRAME_COUNT)
        started = True
        result.update(receive_burst(vector, direction, FRAME_COUNT))
        result.update(get_result(connection))
        started = False
        print_result(result, FRAME_COUNT)

    except (RuntimeError, OSError, KeyboardInterrupt) as error:
        # Preserve partial MCU counters when a data or bus check fails.
        if started:
            try:
                result.update(get_result(connection))
            except (RuntimeError, OSError):
                pass
        status = "FAIL"
        description = str(error)
        if isinstance(error, KeyboardInterrupt):
            status = "INTERRUPTED"
            description = "Benchmark interrupted by the user."
        save_result(path, configuration, direction, run_number, status, result, description)
        raise

    save_result(path, configuration, direction, run_number, "PASS", result)
    return result


def main():
    parser = argparse.ArgumentParser(description="LIN master benchmark with VN1630 and ST-LINK VCP.")
    parser.add_argument("--port", default="COM21", help="ST-LINK virtual COM port, for example COM7")
    parser.add_argument("--channel", type=int, default=0, help="Vector LIN channel index printed by LIN.py")
    args = parser.parse_args()
    if FRAME_COUNT < 2 or FRAME_COUNT > 0xFFFFFFFF // FRAME_TIME_BUDGET_US or REPEAT_COUNT < 1:
        raise RuntimeError("Use at least two frames, a run shorter than one timer period, and at least one repetition.")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    output_directory = Path(__file__).resolve().parent / "output"
    output_directory.mkdir(parents=True, exist_ok=True)
    path = output_directory / f"LIN_bench_{timestamp}.json"
    configuration = {"channel": args.channel, "serial_port": args.port, "serial_baudrate": SERIAL_BAUDRATE, "lin_bitrate": BAUDRATE, "schedule": "back_to_back", "checksum": "enhanced", "mcu_tx_id": MCU_TX_ID, "mcu_rx_id_base": MCU_RX_ID_BASE, "rx_response_count": RX_RESPONSE_COUNT, "payload_bytes": PAYLOAD_SIZE, "expected_frames": FRAME_COUNT, "repeat_count": REPEAT_COUNT}
    print(f"LIN: {BAUDRATE:,} bit/s, back-to-back frames, {FRAME_COUNT} frames per direction.")
    print("PC_TO_MCU: preloaded IDs 0x20..0x2F, cyclic sequence 0..15.")
    print(f"Results file: {path}")

    vector = VectorLin()
    try:
        vector.open(args.channel)
        with serial.Serial(args.port, SERIAL_BAUDRATE, timeout=0.05, write_timeout=COMMAND_TIMEOUT_SECONDS) as connection:
            connection.reset_input_buffer()
            try:
                for direction in ("PC_TO_MCU", "MCU_TO_PC"):
                    throughputs = []
                    for run_number in range(1, REPEAT_COUNT + 1):
                        result = run_test(connection, vector, path, configuration, direction, run_number)
                        throughputs.append(result["payload_mbits_per_second"] * 1000)
                    print(f"{direction}: mean {mean(throughputs):.3f} kbit/s; range {min(throughputs):.3f} to {max(throughputs):.3f} kbit/s")
            finally:
                # Stop master headers before releasing the responder channel.
                try:
                    send_command(connection, CMD_RESET)
                except (RuntimeError, OSError) as error:
                    print(f"MCU reset command failed: {error}")
    finally:
        vector.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nBenchmark interrupted.")
        raise SystemExit(1)
    except (RuntimeError, OSError) as error:
        print(f"\nBenchmark failed: {error}")
        raise SystemExit(1)
