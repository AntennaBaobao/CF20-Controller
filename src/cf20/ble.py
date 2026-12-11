"""One BLE session, independent of the selected output mode."""

import asyncio
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from threading import Thread
import time

from bleak import BleakClient, BleakScanner

from .outputs import OutputRouter
from .settings import Mode, Profile
from .protocol import NOTIFY, decode, is_cf20


@dataclass(frozen=True, slots=True)
class Device:
    address: str
    name: str
    rssi: int
    recognized: bool


class BluetoothWorker:
    def __init__(self, events: SimpleQueue, profiles: dict[Mode, Profile] | None = None):
        self.events = events
        self.commands = SimpleQueue()
        self.router = OutputRouter(lambda text: self.emit("output", text), profiles)
        self.found = {}
        self.running = False
        self.job: asyncio.Task | None = None
        self.token = None
        self.listening = False
        self.sample_time = 0.0
        self.sample_buttons = 0
        self.last_data = 0.0
        self.thread = Thread(target=self.run, name="CF20 BLE", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def send(self, command: str, argument=None) -> None:
        self.commands.put((command, argument))

    def emit(self, kind: str, value) -> None:
        self.events.put((kind, value))

    def link(self, state: str, text: str) -> None:
        self.emit("link", (state, text))

    def run(self) -> None:
        try:
            asyncio.run(self.loop())
        except Exception as error:
            self.router.reset()
            self.link("idle", f"蓝牙工作线程异常。{type(error).__name__} · {error}")

    async def loop(self) -> None:
        self.running = True
        while self.running:
            for _ in range(32):
                try:
                    command, argument = self.commands.get_nowait()
                except Empty:
                    break
                self.dispatch(command, argument)
                if not self.running:
                    break
            if not self.running:
                break

            now = time.monotonic()
            if self.listening and self.last_data and now - self.last_data > 2.5:
                self.last_data = 0.0
                self.router.reset()
                self.link("connected", "蓝牙在线，暂时没有手柄数据。按一下手柄唤醒。")
                self.emit("sample", None)
            self.router.tick(now)
            await asyncio.sleep(0.02)

        if self.job is not None and not self.job.done():
            self.job.cancel()
            await asyncio.gather(self.job, return_exceptions=True)
        self.router.reset()
        self.emit("stopped", None)

    def dispatch(self, command: str, argument) -> None:
        busy = self.job is not None and not self.job.done()
        if command == "scan" and not busy:
            self.launch(self.scan())
        elif command == "connect" and not busy:
            device = self.found.get(argument)
            if device is None:
                self.link("idle", "请先重新扫描并选择手柄。")
            else:
                self.launch(self.connect(device))
        elif command in ("disconnect", "close"):
            self.router.reset()
            self.listening = False
            self.token = None
            if busy:
                self.link("disconnecting", "正在断开")
                self.job.cancel()
            else:
                self.link("idle", "未连接")
            if command == "close":
                self.running = False
        elif command == "mode":
            self.router.switch(Mode(argument))
        elif command == "profiles":
            self.router.configure(argument)
        elif command == "pause":
            self.router.set_paused(bool(argument))
        elif command == "recenter":
            self.router.recenter()

    def launch(self, operation) -> None:
        self.job = asyncio.create_task(operation)
        self.job.add_done_callback(self.finished)

    def finished(self, task) -> None:
        if task is self.job and task.cancelled():
            self.link("idle", "操作已取消")

    async def scan(self) -> None:
        self.link("scanning", "正在扫描蓝牙。请按一下 CF20 的按键唤醒。")
        try:
            found = await BleakScanner.discover(timeout=5.0, return_adv=True)
            devices = []
            self.found.clear()
            for address, (device, advertisement) in found.items():
                name = advertisement.local_name or device.name or "未命名 BLE 设备"
                recognized = is_cf20(name, advertisement.service_uuids or [])
                if not recognized and device.name:
                    recognized = is_cf20(device.name, [])
                self.found[address] = device
                devices.append(Device(address, name, advertisement.rssi, recognized))
            devices.sort(key=lambda item: (not item.recognized, -item.rssi))
            self.emit("devices", devices)
            matches = sum(item.recognized for item in devices)
            self.link("idle", f"找到 {matches} 个疑似 CF20。选中手柄后点连接。" if matches else
                      "没有匹配到 CF20 名称。唤醒后重扫，也可查看其他 BLE 设备。")
        except asyncio.CancelledError:
            self.link("idle", "已取消扫描")
            raise
        except Exception as error:
            self.link("idle", f"扫描失败。{type(error).__name__} · {error}")

    async def connect(self, device) -> None:
        self.link("connecting", "正在连接 CF20 并订阅输入数据")
        disconnected = asyncio.Event()
        loop = asyncio.get_running_loop()
        token, client = object(), None
        self.token = token
        self.last_data = 0.0
        self.sample_time = 0.0
        self.sample_buttons = 0
        self.router.reset()
        result = "手柄已断开"
        try:
            client = BleakClient(
                device,
                disconnected_callback=lambda _: loop.call_soon_threadsafe(disconnected.set),
                timeout=10.0,
                winrt={"use_cached_services": False},
            )
            await asyncio.wait_for(client.connect(), timeout=14.0)
            characteristic = client.services.get_characteristic(NOTIFY)
            if characteristic is None:
                raise RuntimeError("设备没有 CF20 输入特征，请确认选中的蓝牙设备。")
            self.listening = True
            await asyncio.wait_for(
                client.start_notify(characteristic, lambda _, data: self.packet(token, data)),
                timeout=6.0,
            )
            if not self.last_data:
                self.link("connected", "蓝牙已连接，等待 CF20 数据")
            await disconnected.wait()
        except asyncio.CancelledError:
            result = "已断开"
            raise
        except Exception as error:
            result = (
                f"连接失败。{type(error).__name__} · {error}。"
                "请退出其他 CF20 工具，断开手机连接，唤醒手柄后重新扫描。"
            )
        finally:
            self.token = None
            self.listening = False
            self.last_data = 0.0
            self.router.reset()
            self.emit("sample", None)
            if client is not None:
                try:
                    await asyncio.wait_for(client.disconnect(), timeout=4.0)
                except (Exception, asyncio.CancelledError):
                    pass
            self.link("idle", result)

    def packet(self, token, raw: bytearray) -> None:
        if not self.listening or self.token is not token:
            return
        report = decode(raw)
        if report is None:
            return
        now = time.monotonic()
        if not self.last_data:
            self.link("connected", "CF20 已连接，收到有效数据")
        self.last_data = now
        self.router.report(report, now)
        if report.buttons != self.sample_buttons or now - self.sample_time >= 0.12:
            self.sample_time = now
            self.sample_buttons = report.buttons
            self.emit("sample", report)
