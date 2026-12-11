"""Mode outputs and the state machine that owns their lifetimes."""

from dataclasses import replace
import math
import secrets
import socket
import time

from .protocol import (
    ACK, ACK_DEVICE, ACK_TRACKING, ACTIVE, BACK, FRAME, HOME, IDENTITY, PAD,
    POSE_VALID, TOUCHING, TRIGGER, VIVE_HOST, VOLUME_DOWN,
    Report, adjustable_steam_pose, clamp, pointing_angles, relative, touch_axes,
)
from .settings import Mode, Profile, default_profile
from .vigem import XboxDevice, XboxReport
from .winmouse import WinMouse


VIVE_BITS = {"trigger": TRIGGER, "pad": PAD, "menu": BACK, "system": HOME, "grip": VOLUME_DOWN}
XBOX_BITS = {
    "a": 0x1000, "b": 0x2000, "x": 0x4000, "y": 0x8000,
    "lb": 0x0100, "rb": 0x0200, "view": 0x0020, "menu": 0x0010,
    "l3": 0x0040, "r3": 0x0080,
    "dpad_up": 0x0001, "dpad_down": 0x0002, "dpad_left": 0x0004, "dpad_right": 0x0008,
}


def button_word(actions: frozenset[str], mapping: dict[str, int]) -> int:
    result = 0
    for action in actions:
        result |= mapping.get(action, 0)
    return result


class ViveOutput:
    def __init__(self, status, profile: Profile | None = None):
        self.status = status
        self.profile = profile or default_profile(Mode.VIVE)
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind((VIVE_HOST[0], 0))
        self.socket.setblocking(False)
        self.session = secrets.randbits(32) or 1
        self.sequence = 0
        self.recenter_serial = 1
        self.origin = None
        self.attitude = IDENTITY
        self.attitude_time = float("-inf")
        self.buttons = 0
        self.previous_actions: frozenset[str] = frozenset()
        self.touch = None
        self.sent = 0.0
        self.ack_time = float("-inf")
        self.ack_flags = 0
        self.description = ""
        self.tick(time.monotonic())

    def send(self, now: float, active: bool) -> None:
        self.sequence = (self.sequence + 1) & 0xFFFFFFFF
        flags = ACTIVE if active else 0
        if active and now - self.attitude_time <= 0.6:
            flags |= POSE_VALID
        if active and self.touch is not None:
            flags |= TOUCHING
        x, y = touch_axes(self.touch if active else None)
        frame = FRAME.pack(
            b"CF20", 1, flags, 0, self.session, self.sequence,
            self.buttons if active else 0, self.recenter_serial, *self.attitude, x, y,
        )
        try:
            self.socket.sendto(frame, VIVE_HOST)
        except (BlockingIOError, ConnectionResetError):
            pass
        self.sent = now

    def report(self, report: Report, now: float) -> None:
        actions = self.profile.active(report.buttons)
        if "recenter" in actions and "recenter" not in self.previous_actions:
            self.recenter(report)
        self.previous_actions = actions
        self.buttons = button_word(actions, VIVE_BITS)
        self.touch = report.touch
        if report.attitude is not None:
            if self.origin is None:
                self.origin = report.attitude
            self.attitude = adjustable_steam_pose(
                relative(report.attitude, self.origin),
                flip_horizontal=self.profile.flip_horizontal,
                flip_vertical=self.profile.flip_vertical,
                sensitivity=self.profile.sensitivity,
            )
            self.attitude_time = now
        self.send(now, True)

    def recenter(self, report: Report | None) -> None:
        self.origin = report.attitude if report is not None else None
        self.attitude_time = float("-inf")
        self.attitude = IDENTITY
        self.recenter_serial = (self.recenter_serial + 1) & 0xFFFFFFFF

    def tick(self, now: float) -> None:
        for _ in range(12):
            try:
                packet, sender = self.socket.recvfrom(80)
            except (BlockingIOError, ConnectionResetError):
                break
            if sender != VIVE_HOST or len(packet) != ACK.size:
                continue
            magic, version, flags, _, session, _ = ACK.unpack(packet)
            if magic == b"C20A" and version == 1 and session == self.session:
                self.ack_time, self.ack_flags = now, flags

        if now - self.ack_time > 1.3:
            label = "等待 Vive 驱动回应。请确认已登记驱动，并已重启 SteamVR。"
        elif self.ack_flags & ACK_TRACKING:
            label = "Vive 驱动已接收 · 控制器姿态有效"
        elif self.ack_flags & ACK_DEVICE:
            label = "Vive 控制器已登记 · 等待头显或手柄姿态"
        else:
            label = "Vive 驱动在线 · 等待 SteamVR 接受控制器"
        if label != self.description:
            self.description = label
            self.status(label)

        if now - self.sent >= 0.10:
            self.send(now, True)

    def close(self) -> None:
        try:
            self.send(time.monotonic(), False)
        finally:
            self.socket.close()


class XboxOutput:
    def __init__(self, status, profile: Profile | None = None):
        self.profile = profile or default_profile(Mode.XBOX)
        self.device = XboxDevice()
        self.previous = None
        status("虚拟 Xbox 360 手柄已连接")

    def report(self, report: Report, now: float) -> None:
        actions = self.profile.active(report.buttons)
        buttons = button_word(actions, XBOX_BITS)
        x, y = touch_axes(report.touch)
        x *= self.profile.sensitivity * (-1 if self.profile.flip_horizontal else 1)
        y *= self.profile.sensitivity * (-1 if self.profile.flip_vertical else 1)
        values = (buttons, 255 if "lt" in actions else 0, 255 if "rt" in actions else 0, self.axis(x), self.axis(y))
        if values != self.previous:
            buttons, left, right, x, y = values
            self.device.update(XboxReport(buttons, left, right, 0, 0, x, y))
            self.previous = values

    @staticmethod
    def axis(value: float) -> int:
        value = clamp(value, -1, 1)
        if abs(value) <= 0.12:
            return 0
        return round(math.copysign((abs(value) - 0.12) / 0.88 * 32767, value))

    def recenter(self, report: Report | None) -> None:
        pass

    def tick(self, now: float) -> None:
        pass

    def close(self) -> None:
        self.device.close()


class MouseOutput:
    def __init__(self, mode: Mode, status, profile: Profile | None = None):
        self.mode = mode
        self.profile = profile or default_profile(mode)
        self.mouse = WinMouse()
        self.previous_actions: frozenset[str] = frozenset()
        self.origin = None
        self.angles = None
        self.contact = None
        self.fraction = [0.0, 0.0]
        self.air_gain = max(self.mouse.width(), 800) / math.radians(50)
        self.horizontal_gain = self.profile.sensitivity * (-1 if self.profile.flip_horizontal else 1)
        self.vertical_gain = self.profile.sensitivity * (-1 if self.profile.flip_vertical else 1)
        status("飞鼠已启用" if mode == Mode.AIR else "触摸板鼠标已启用")

    def report(self, report: Report, now: float) -> None:
        actions = self.profile.active(report.buttons)
        for name in ("left", "right", "middle", "back"):
            self.mouse.button(name, name in actions)
        new_actions = actions - self.previous_actions
        self.previous_actions = actions
        wheel = ("scroll_up" in new_actions) - ("scroll_down" in new_actions)
        if wheel:
            self.mouse.scroll(wheel)
        if "recenter" in new_actions:
            self.recenter(report)

        if self.mode == Mode.AIR and report.attitude is not None:
            self.air(report.attitude)
        elif self.mode == Mode.TOUCH:
            self.touch(report.touch)

    def move(self, dx: float, dy: float) -> None:
        self.fraction[0] += dx * self.horizontal_gain
        self.fraction[1] += dy * self.vertical_gain
        px, py = (int(value) for value in self.fraction)
        if px or py:
            self.mouse.move(px, py)
            self.fraction[0] -= px
            self.fraction[1] -= py

    def air(self, attitude) -> None:
        if self.origin is None:
            self.origin = attitude
        yaw, pitch = pointing_angles(relative(attitude, self.origin))
        if self.angles is None:
            self.angles = (yaw, pitch)
            return
        delta_x = math.remainder(yaw - self.angles[0], 2 * math.pi)
        delta_y = pitch - self.angles[1]
        distance = math.hypot(delta_x, delta_y)
        if distance < 0.0015:
            return
        self.angles = (yaw, pitch)
        if distance < 0.48:
            self.move(delta_x * self.air_gain, -delta_y * self.air_gain)

    def touch(self, position) -> None:
        old, self.contact = self.contact, position
        if old is None or position is None:
            self.fraction[:] = [0.0, 0.0]
            return
        dx, dy = position[0] - old[0], position[1] - old[1]
        if max(abs(dx), abs(dy)) < 64:
            self.move(dx * 4.0, dy * 4.0)

    def recenter(self, report: Report | None) -> None:
        self.origin = report.attitude if report is not None else None
        self.angles = None
        self.contact = None
        self.fraction[:] = [0.0, 0.0]
        self.mouse.center()

    def tick(self, now: float) -> None:
        pass

    def close(self) -> None:
        self.mouse.close()


class OutputRouter:
    def __init__(self, status, profiles: dict[Mode, Profile] | None = None):
        self.status = status
        self.profiles = dict(profiles) if profiles is not None else {mode: default_profile(mode) for mode in Mode}
        self.mode = Mode.VIVE
        self.last = None
        self.output = None
        self.paused = False
        self.failed = False
        self.blocked_buttons = 0
        self.blocked_touch = False

    def switch(self, mode: Mode) -> None:
        if mode != self.mode or self.failed:
            self.mode = mode
            self._restart()

    def configure(self, profiles: dict[Mode, Profile]) -> None:
        changed = profiles[self.mode] != self.profiles[self.mode]
        self.profiles = dict(profiles)
        if changed or self.failed:
            self._restart()

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self._restart()

    def _restart(self) -> None:
        self._close()
        self.failed = False
        self._hold_until_release()
        if self.paused:
            self.status("输出已暂停")
        elif self.last is not None:
            self._open()
        else:
            self.status("等待手柄数据")

    def report(self, report: Report, now: float) -> None:
        first = self.last is None
        self.last = report
        if first:
            self._hold_until_release()
        if self.paused or self.failed:
            return
        if self.output is None:
            self._open()
        if self.output is None:
            return
        self.blocked_buttons &= report.buttons
        self.blocked_touch &= report.touch is not None
        filtered = replace(
            report,
            buttons=report.buttons & ~self.blocked_buttons,
            touch=None if self.blocked_touch else report.touch,
        )
        try:
            self.output.report(filtered, now)
        except (OSError, RuntimeError) as error:
            self._fail(error)

    def recenter(self) -> None:
        if self.output is None or self.mode == Mode.XBOX:
            return
        try:
            self.output.recenter(self.last)
        except (OSError, RuntimeError) as error:
            self._fail(error)

    def tick(self, now: float) -> None:
        if self.output is not None:
            try:
                self.output.tick(now)
            except (OSError, RuntimeError) as error:
                self._fail(error)

    def reset(self) -> None:
        self._close()
        self.last = None
        self.failed = False
        self._hold_until_release()
        self.status("输出已暂停" if self.paused else "等待手柄数据")

    def _hold_until_release(self) -> None:
        self.blocked_buttons = self.last.buttons if self.last else 0
        self.blocked_touch = bool(self.last and self.last.touch is not None)

    def _open(self) -> None:
        profile = self.profiles[self.mode]
        try:
            if self.mode == Mode.VIVE:
                self.output = ViveOutput(self.status, profile)
            elif self.mode == Mode.XBOX:
                self.output = XboxOutput(self.status, profile)
            else:
                self.output = MouseOutput(self.mode, self.status, profile)
        except (OSError, RuntimeError) as error:
            self._fail(error)

    def _fail(self, error: Exception) -> None:
        self.failed = True
        self._close()
        self.status(str(error))

    def _close(self) -> None:
        output, self.output = self.output, None
        if output is not None:
            try:
                output.close()
            except (OSError, RuntimeError):
                pass
