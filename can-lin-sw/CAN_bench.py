"""CAN benchmark PC node. TX and RX in this module refer to the PC.

Test directions explicitly identify both nodes: PC_TO_MCU and MCU_TO_PC.
"""

from canlib import Frame, canlib
import struct
import time

import json

from datetime import datetime
from pathlib import Path
from statistics import mean

CHANNEL = 0

ARBITRATION_BITRATE = 1_000_000
DATA_BITRATE = 5_000_000

COMMAND_ID = 0x100
RESPONSE_ID = 0x101
DATA_ID = 0x123

CMD_ARM_RX = 0x01
CMD_START_TX = 0x02
CMD_GET_RESULT = 0x03
CMD_RESET = 0x04
RSP_READY = 0x80
RSP_ERROR = 0xFF
RSP_RESULT = 0x81

PAYLOAD_SIZE = 64
SEQUENCE_SIZE = 4

FRAME_COUNT = 10000
REPEAT_COUNT = 1
COMMAND_TIMEOUT_MS = 2000

TX_STALL_TIMEOUT_SECONDS = 2.0
TX_DRAIN_TIMEOUT_MS = 5000

RX_IDLE_TIMEOUT_SECONDS = 2.0
RX_TOTAL_TIMEOUT_SECONDS = 60.0


# Little-endian: one command byte followed by one uint32 argument.
CONTROL_MESSAGE = struct.Struct("<BI")

# Response byte, five uint32 values, and three trailing padding bytes.
RESULT_MESSAGE = struct.Struct("<B5I3x")

# The sequence number occupies bytes 0–3.
# The remaining bytes contain a repeatable verification pattern.
DATA_PATTERN = bytes(range(SEQUENCE_SIZE, PAYLOAD_SIZE))

FRAME_FLAGS = canlib.MessageFlag.STD | canlib.MessageFlag.FDF | canlib.MessageFlag.BRS

TX_NOTIFICATION_FLAGS = (
    canlib.MessageFlag.TXACK | canlib.MessageFlag.LOCAL_TXACK | canlib.MessageFlag.TXRQ
)


def create_data_frame(sequence):
    """Build one 64-byte CAN FD benchmark frame."""

    # Encode the frame number as four little-endian bytes.
    sequence_bytes = sequence.to_bytes(SEQUENCE_SIZE, byteorder="little")

    payload = sequence_bytes + DATA_PATTERN

    return Frame(id_=DATA_ID, data=payload, dlc=PAYLOAD_SIZE, flags=FRAME_FLAGS)


def configure_channel(channel):
    """Configure CAN FD communication at 1/5 Mbit/s."""

    channel.setBusParams(freq=ARBITRATION_BITRATE, tseg1=15, tseg2=4, sjw=4, noSamp=1)

    channel.setBusParamsFd(freq_brs=DATA_BITRATE, tseg1_brs=12, tseg2_brs=3, sjw_brs=3)

    # Normal mode enables transmission, reception, and CAN acknowledgements.
    channel.setBusOutputControl(canlib.Driver.NORMAL)

    # Express received Kvaser timestamps in microseconds.
    channel.iocontrol.timer_scale = 1


def check_can_errors(frame):
    """Reject receive-buffer overruns and CAN bus errors."""

    if frame.flags & canlib.MessageFlag.OVERRUN:
        raise RuntimeError("Kvaser hardware or driver receive-buffer overrun.")

    error_flags = canlib.MessageFlag.ERROR_FRAME | canlib.MessageFlag.BUSERR

    if frame.flags & error_flags:
        raise RuntimeError(f"CAN bus error detected: flags 0x{int(frame.flags):08X}.")


def send_command(channel, command, argument=0, expected_response=RSP_READY):
    """Send one command and return its expected MCU response."""

    payload = CONTROL_MESSAGE.pack(command, argument)

    frame = Frame(id_=COMMAND_ID, data=payload, dlc=CONTROL_MESSAGE.size, flags=FRAME_FLAGS)

    # Confirm transmission of the control frame.
    channel.writeWait(frame, timeout=COMMAND_TIMEOUT_MS)

    # Use PC time to limit the response wait.
    deadline = time.monotonic() + COMMAND_TIMEOUT_MS / 1000

    while time.monotonic() < deadline:
        try:
            response = channel.read(timeout=50)

        except canlib.CanNoMsg:
            continue

        check_can_errors(response)

        if response.id != RESPONSE_ID:
            continue

        if response.flags & canlib.MessageFlag.EXT:
            continue

        if response.flags & canlib.MessageFlag.RTR:
            continue

        if not response.flags & canlib.MessageFlag.FDF:
            raise RuntimeError("MCU response must use CAN FD.")

        payload = bytes(response.data)

        if len(payload) == 0:
            raise RuntimeError("MCU response is empty.")

        response_code = payload[0]

        if response_code == RSP_ERROR:
            if len(payload) != CONTROL_MESSAGE.size:
                raise RuntimeError("MCU error response must contain 5 bytes.")

            _, error_code = CONTROL_MESSAGE.unpack(payload)

            raise RuntimeError(f'MCU rejected command 0x{command:02X}: error code {error_code}.')

        if response_code != expected_response:
            raise RuntimeError(f"Unexpected MCU response: 0x{response_code:02X}.")

        if expected_response == RSP_READY:
            if len(payload) != CONTROL_MESSAGE.size:
                raise RuntimeError("MCU READY response must contain 5 bytes.")

            _, value = CONTROL_MESSAGE.unpack(payload)

            if value != argument:
                raise RuntimeError(f'MCU accepted argument {value}, but Python requested {argument}.')

        return payload

    raise RuntimeError(f"MCU response timeout for command 0x{command:02X}.")


def transmit_burst(channel, frame_count):
    """Transmit a finite burst from the PC and confirm CAN transmission completion."""

    tx_queue_full_retries = 0

    for sequence in range(frame_count):
        frame = create_data_frame(sequence)

        # Limit how long this frame can wait for transmit queue space.
        deadline = time.monotonic() + TX_STALL_TIMEOUT_SECONDS

        while True:
            try:
                channel.write(frame)
                break

            except canlib.CanError as error:
                if error.status != canlib.Error.TXBUFOFL:
                    raise

                # Retry the same frame to preserve the sequence.
                tx_queue_full_retries += 1

                if time.monotonic() >= deadline:
                    raise RuntimeError(f'Kvaser transmit queue stalled at frame {sequence}.') from error

    # Confirm that the final queued frames have reached the CAN bus.
    channel.writeSync(timeout=TX_DRAIN_TIMEOUT_MS)

    return tx_queue_full_retries


def test_pc_to_mcu(channel, frame_count):
    """Send benchmark frames to the MCU receiver."""

    if frame_count < 2 or frame_count > 0xFFFFFFFF:
        raise RuntimeError("Frame count must be between 2 and 4294967295.")

    print(f"\nPC -> MCU: preparing {frame_count:,} frames...")

    send_command(channel, command=CMD_ARM_RX, argument=frame_count)

    print("MCU RX ready. Starting PC TX burst...")

    tx_queue_full_retries = transmit_burst(channel, frame_count)

    # Print the summary after the burst to keep transmission continuous.
    print(f"PC TX completed through Kvaser: {frame_count:,} frames")
    print(f"CAN payload transmitted: {frame_count * PAYLOAD_SIZE:,} bytes")
    print(f"PC TX queue-full retries: {tx_queue_full_retries:,}")

    result = get_result(channel)

    print_result(result, expected_count=frame_count)

    result["pc_tx_queue_full_retries"] = tx_queue_full_retries

    return result


def test_mcu_to_pc(channel, frame_count):
    """Receive MCU transmissions and evaluate MCU timing."""

    if frame_count < 2 or frame_count > 0xFFFFFFFF:
        raise RuntimeError("Frame count must be between 2 and 4294967295.")

    print(f"\nMCU -> PC: preparing {frame_count:,} frames...")

    # Clear old messages before requesting the new burst.
    channel.iocontrol.flush_rx_buffer()

    send_command(channel, command=CMD_START_TX, argument=frame_count)

    # Begin draining reception immediately after READY.
    rx_frames = receive_burst(channel, frame_count)

    result = get_result(channel)
    result["pc_rx_frames"] = rx_frames

    print(f"PC RX verified frames: {rx_frames:,}")

    print_result(result, expected_count=frame_count)

    return result


def get_result(channel):
    """Request and decode the completed MCU benchmark result."""

    payload = send_command(channel, command=CMD_GET_RESULT, expected_response=RSP_RESULT)

    if len(payload) != RESULT_MESSAGE.size:
        raise RuntimeError("MCU result must contain 24 bytes.")

    response_code, mcu_frame_count, mcu_elapsed_us, mcu_sequence_errors, mcu_data_errors, mcu_error_flags = RESULT_MESSAGE.unpack(payload)

    return {
        "mcu_frame_count": mcu_frame_count,
        "mcu_elapsed_us": mcu_elapsed_us,
        "mcu_sequence_errors": mcu_sequence_errors,
        "mcu_data_errors": mcu_data_errors,
        "mcu_error_flags": mcu_error_flags,
    }


def print_result(result, expected_count):
    """Validate the MCU result and print payload throughput."""

    print(f"\nMCU completed frames: {result['mcu_frame_count']:,}")
    print(f"MCU elapsed time: {result['mcu_elapsed_us']:,} us")
    print(f"MCU sequence errors: {result['mcu_sequence_errors']:,}")
    print(f"MCU data errors: {result['mcu_data_errors']:,}")
    print(f"MCU error flags: 0x{result['mcu_error_flags']:08X}")

    valid = (
        result["mcu_frame_count"] == expected_count
        and result["mcu_frame_count"] > 1
        and result["mcu_elapsed_us"] > 0
        and result["mcu_sequence_errors"] == 0
        and result["mcu_data_errors"] == 0
        and result["mcu_error_flags"] == 0
    )

    if not valid:
        raise RuntimeError('Benchmark failed its frame-count, integrity, or timing checks.')

    elapsed_seconds = result["mcu_elapsed_us"] / 1_000_000

    # First-to-last timing spans one fewer interval than the frame count.
    measured_intervals = result["mcu_frame_count"] - 1

    frames_per_second = measured_intervals / elapsed_seconds
    payload_bytes_per_second = frames_per_second * PAYLOAD_SIZE

    result["frames_per_second"] = frames_per_second
    result["payload_kbytes_per_second"] = payload_bytes_per_second / 1000
    result["payload_mbits_per_second"] = payload_bytes_per_second * 8 / 1_000_000

    print(f"Frame rate: {frames_per_second:,.2f} frames/s")
    print(f"CAN payload throughput: {result['payload_kbytes_per_second']:,.2f} kB/s ({result['payload_mbits_per_second']:.3f} Mbit/s)")


def receive_burst(channel, frame_count):
    """Receive and verify the MCU data burst at the PC."""

    rx_frames = 0

    now = time.monotonic()
    idle_deadline = now + RX_IDLE_TIMEOUT_SECONDS
    total_deadline = now + RX_TOTAL_TIMEOUT_SECONDS

    while rx_frames < frame_count:
        now = time.monotonic()

        if now >= total_deadline:
            raise RuntimeError(f'Receive test exceeded its total timeout. Received {rx_frames:,} of {frame_count:,} frames.')

        if now >= idle_deadline:
            raise RuntimeError(f'CAN reception stalled. Received {rx_frames:,} of {frame_count:,} frames.')

        try:
            frame = channel.read(timeout=50)

        except canlib.CanNoMsg:
            continue

        check_can_errors(frame)

        if frame.flags & TX_NOTIFICATION_FLAGS:
            continue

        if frame.id != DATA_ID:
            continue

        if frame.flags & canlib.MessageFlag.EXT:
            continue

        if frame.flags & canlib.MessageFlag.RTR:
            continue

        if not frame.flags & canlib.MessageFlag.FDF:
            raise RuntimeError("Benchmark data must use CAN FD.")

        if not frame.flags & canlib.MessageFlag.BRS:
            raise RuntimeError("Benchmark data must enable BRS.")

        payload = bytes(frame.data)

        if len(payload) != PAYLOAD_SIZE:
            raise RuntimeError(f'Frame {rx_frames}: expected {PAYLOAD_SIZE} data bytes, received {len(payload)}.')

        sequence = int.from_bytes(payload[:SEQUENCE_SIZE], byteorder="little")

        if sequence != rx_frames:
            raise RuntimeError(f'Sequence error: expected {rx_frames}, received {sequence}.')

        if payload[SEQUENCE_SIZE:] != DATA_PATTERN:
            raise RuntimeError(f"Data pattern error in frame {sequence}.")

        rx_frames += 1

        # Extend the idle deadline after each verified benchmark frame.
        idle_deadline = time.monotonic() + RX_IDLE_TIMEOUT_SECONDS

    return rx_frames


def save_result(result_path, direction, run_number, result, status="PASS", error=""):
    """Save one benchmark attempt in the session JSON file."""

    if result_path.exists():
        with result_path.open("r", encoding="utf-8") as source:
            report = json.load(source)

    else:
        report = {
            "configuration": {
                "channel": CHANNEL,
                "arbitration_bitrate": ARBITRATION_BITRATE,
                "data_bitrate": DATA_BITRATE,
                "payload_bytes": PAYLOAD_SIZE,
                "expected_frames": FRAME_COUNT,
                "repeat_count": REPEAT_COUNT,
            },
            "runs": [],
        }

    entry = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "direction": direction,
        "run": run_number,
        "status": status,
        "error": error,
        "measurements": result,
    }

    report["runs"].append(entry)

    # Write the complete updated report before replacing the previous file.
    temporary_path = result_path.with_suffix(".tmp")

    with temporary_path.open("w", encoding="utf-8") as output:
        json.dump(report, output, indent=4, ensure_ascii=False, allow_nan=False)
        output.write("\n")

    temporary_path.replace(result_path)


def run_test(channel, result_path, direction, run_number, test_function):
    """Reset the MCU, execute one test, and save its outcome."""

    print(f"\n--- {direction}: " f"run {run_number}/{REPEAT_COUNT} ---")

    try:
        send_command(channel, command=CMD_RESET)

        # Call the selected directional test using the same configuration.
        result = test_function(channel, frame_count=FRAME_COUNT)

    except (canlib.CanError, RuntimeError, KeyboardInterrupt) as error:
        status = "FAIL"
        description = str(error)

        if isinstance(error, KeyboardInterrupt):
            status = "INTERRUPTED"
            description = "Benchmark interrupted by the user."

        save_result(result_path, direction, run_number, result={}, status=status, error=description)

        raise

    save_result(result_path, direction, run_number, result)

    return result


def print_summary(direction, results):
    """Print the mean and range of validated payload throughput."""

    throughputs = []

    for result in results:
        throughputs.append(result["payload_mbits_per_second"])

    print(f"\n{direction} summary")
    print(f"Valid runs: {len(throughputs)}")
    print(f"Mean payload throughput: {mean(throughputs):.3f} Mbit/s")
    print(f'Payload throughput range: {min(throughputs):.3f} to {max(throughputs):.3f} Mbit/s')


def main():
    channel_count = canlib.getNumberOfChannels()

    print("Available CAN channels:")

    for index in range(channel_count):
        information = canlib.ChannelData(index)
        print(f"  {index}: {information.channel_name}")

    if CHANNEL < 0 or CHANNEL >= channel_count:
        raise RuntimeError(f'Channel {CHANNEL} is unavailable. Check the connection and CHANNEL setting.')

    # The context manager closes the handle when this block finishes.
    with canlib.openChannel(channel=CHANNEL, flags=canlib.Open.CAN_FD) as channel:
        configure_channel(channel)

        channel.busOn()

        try:
            print(f"\nSelected channel: {CHANNEL}")
            print(f'CAN FD configuration accepted: {ARBITRATION_BITRATE:,} / {DATA_BITRATE:,} bit/s')

            if REPEAT_COUNT < 1:
                raise RuntimeError("REPEAT_COUNT must be at least 1.")

            # Clear old responses before the first reset exchange.
            channel.iocontrol.flush_rx_buffer()

            # Create a separate output filename for this experiment.
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            output_directory = Path(__file__).resolve().parent / "output"
            output_directory.mkdir(parents=True, exist_ok=True)
            result_path = output_directory / f"CAN_bench_{timestamp}.json"

            print(f"\nResults file: {result_path}")

            pc_to_mcu_results = []

            for run_number in range(1, REPEAT_COUNT + 1):
                result = run_test(channel, result_path, direction='PC_TO_MCU', run_number=run_number, test_function=test_pc_to_mcu)

                pc_to_mcu_results.append(result)

            print_summary("PC_TO_MCU", pc_to_mcu_results)

            mcu_to_pc_results = []

            for run_number in range(1, REPEAT_COUNT + 1):
                result = run_test(channel, result_path, direction='MCU_TO_PC', run_number=run_number, test_function=test_mcu_to_pc)

                mcu_to_pc_results.append(result)

            print_summary("MCU_TO_PC", mcu_to_pc_results)

        except (canlib.CanError, RuntimeError, OSError) as error:
            print(f"\nBenchmark failed: {error}")
            raise SystemExit(1)

        finally:
            channel.busOff()

    print("CAN channel closed.")


if __name__ == "__main__":
    try:
        main()

    except KeyboardInterrupt:
        print("\nBenchmark interrupted.")

    except (canlib.CanError, RuntimeError) as error:
        print(f"\nBenchmark failed: {error}")
        raise SystemExit(1)
