#include "network_win.hpp"
#include <openvr_driver_abi.h>
#include <stddef.h>

extern "C" {
int _fltused = 0;

// The driver has a freestanding DLL entry and no C runtime dependency.
void* memset(void* destination, int value, size_t length) {
    auto* bytes = static_cast<unsigned char*>(destination);
    for (size_t i = 0; i < length; ++i) bytes[i] = static_cast<unsigned char>(value);
    return destination;
}

void* memcpy(void* destination, const void* source, size_t length) {
    auto* out = static_cast<unsigned char*>(destination);
    const auto* in = static_cast<const unsigned char*>(source);
    for (size_t i = 0; i < length; ++i) out[i] = in[i];
    return destination;
}
}

namespace {
constexpr uint16_t Port = 47620;
constexpr uint8_t Active = 1;
constexpr uint8_t HasPose = 2;
constexpr uint8_t Touching = 4;
constexpr uint32_t Trigger = 0x01;
constexpr uint32_t Pad = 0x02;
constexpr uint32_t Grip = 0x04;
constexpr uint32_t Home = 0x10;
constexpr uint32_t Back = 0x20;
constexpr char Serial[] = "CF20-VIVE-RIGHT";

struct Frame {
    char magic[4];
    uint8_t version;
    uint8_t flags;
    uint16_t reserved;
    uint32_t session;
    uint32_t sequence;
    uint32_t buttons;
    uint32_t recenter;
    float w, x, y, z;
    float touchX, touchY;
};

struct Reply {
    char magic[4];
    uint8_t version;
    uint8_t flags;
    uint16_t reserved;
    uint32_t session;
    uint32_t sequence;
};

static_assert(sizeof(Frame) == 48);
static_assert(sizeof(Reply) == 16);
static_assert(sizeof(vr::DriverPose_t) == 280);

template<class Interface>
Interface* query(vr::IVRDriverContext* context, const char* name) {
    vr::EVRInitError error = vr::VRInitError_None;
    return static_cast<Interface*>(context->GetGenericInterface(name, &error));
}

bool same_string(const char* left, const char* right) {
    if (!left || !right) return false;
    while (*left && *left == *right) {
        ++left;
        ++right;
    }
    return *left == *right;
}

vr::DriverPose_t empty_pose() {
    vr::DriverPose_t pose{};
    pose.qWorldFromDriverRotation.w = 1;
    pose.qDriverFromHeadRotation.w = 1;
    pose.qRotation.w = 1;
    pose.result = vr::TrackingResult_Uninitialized;
    return pose;
}

struct Inputs {
    vr::VRInputComponentHandle_t triggerClick = 0, triggerValue = 0;
    vr::VRInputComponentHandle_t padClick = 0, padTouch = 0, padX = 0, padY = 0;
    vr::VRInputComponentHandle_t grip = 0, menu = 0, system = 0;
    vr::VRInputComponentHandle_t haptic = 0;
};

class Controller final : public vr::ITrackedDeviceServerDriver {
public:
    void SetInterfaces(vr::IVRServerDriverHost* host, vr::IVRProperties* properties,
                       vr::IVRDriverInput* input, vr::IVRDriverLog* log) {
        host_ = host;
        props_ = properties;
        input_ = input;
        log_ = log;
    }

    vr::EVRInitError Activate(uint32_t index) override {
        const auto container = props_->TrackedDeviceToPropertyContainer(index);
        string_property(container, vr::Prop_TrackingSystemName_String, "CF20");
        string_property(container, vr::Prop_SerialNumber_String, Serial);
        string_property(container, vr::Prop_ModelNumber_String, "Huawei CF20 (Vive)");
        string_property(container, vr::Prop_ManufacturerName_String, "CF20 Controller");
        string_property(container, vr::Prop_ControllerType_String, "vive_controller");
        string_property(container, vr::Prop_InputProfilePath_String, "{htc}/input/vive_controller_profile.json");
        string_property(container, vr::Prop_RenderModelName_String, "vr_controller_vive_1_5");
        int32_t role = vr::TrackedControllerRole_RightHand;
        property(container, vr::Prop_ControllerRoleHint_Int32, &role, sizeof(role), vr::k_unInt32PropertyTag);
        bool wireless = true;
        property(container, vr::Prop_DeviceIsWireless_Bool, &wireless, sizeof(wireless), vr::k_unBoolPropertyTag);

        Inputs inputs{};
        input_->CreateBooleanComponent(container, "/input/trigger/click", &inputs.triggerClick);
        input_->CreateScalarComponent(container, "/input/trigger/value", &inputs.triggerValue,
            vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedOneSided);
        input_->CreateBooleanComponent(container, "/input/trackpad/click", &inputs.padClick);
        input_->CreateBooleanComponent(container, "/input/trackpad/touch", &inputs.padTouch);
        input_->CreateScalarComponent(container, "/input/trackpad/x", &inputs.padX,
            vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedTwoSided);
        input_->CreateScalarComponent(container, "/input/trackpad/y", &inputs.padY,
            vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedTwoSided);
        input_->CreateBooleanComponent(container, "/input/grip/click", &inputs.grip);
        input_->CreateBooleanComponent(container, "/input/application_menu/click", &inputs.menu);
        input_->CreateBooleanComponent(container, "/input/system/click", &inputs.system);
        input_->CreateHapticComponent(container, "/output/haptic", &inputs.haptic);

        AcquireSRWLockExclusive(&lock_);
        index_ = index;
        inputs_ = inputs;
        ReleaseSRWLockExclusive(&lock_);

        if (log_) {
            log_->Log(inputs.triggerClick && inputs.system
                ? "CF20 Vive controller activated."
                : "CF20 Vive controller activated; some Vive input components were rejected.");
        }
        return vr::VRInitError_None;
    }

    void Deactivate() override {
        AcquireSRWLockExclusive(&lock_);
        index_ = vr::k_unTrackedDeviceIndexInvalid;
        inputs_ = Inputs{};
        pose_ = empty_pose();
        ReleaseSRWLockExclusive(&lock_);
    }

    void EnterStandby() override {}
    void* GetComponent(const char*) override { return nullptr; }

    void DebugRequest(const char*, char* response, uint32_t size) override {
        if (response && size) response[0] = '\0';
    }

    vr::DriverPose_t GetPose() override {
        AcquireSRWLockShared(&lock_);
        const vr::DriverPose_t result = pose_;
        ReleaseSRWLockShared(&lock_);
        return result;
    }

    bool Update(const vr::DriverPose_t& pose, const Frame* frame) {
        AcquireSRWLockExclusive(&lock_);
        pose_ = pose;
        const uint32_t index = index_;
        const Inputs h = inputs_;
        ReleaseSRWLockExclusive(&lock_);
        if (index == vr::k_unTrackedDeviceIndexInvalid) return false;

        const uint32_t buttons = frame ? frame->buttons : 0;
        const bool contact = frame && (frame->flags & Touching);
        bool_input(h.triggerClick, buttons & Trigger);
        scalar_input(h.triggerValue, (buttons & Trigger) ? 1.f : 0.f);
        bool_input(h.padClick, buttons & Pad);
        bool_input(h.padTouch, contact || (buttons & Pad));
        scalar_input(h.padX, contact ? frame->touchX : 0.f);
        scalar_input(h.padY, contact ? frame->touchY : 0.f);
        bool_input(h.grip, buttons & Grip);
        bool_input(h.menu, buttons & Back);
        bool_input(h.system, buttons & Home);
        host_->TrackedDevicePoseUpdated(index, pose, sizeof(pose));
        return true;
    }

private:
    void property(vr::PropertyContainerHandle_t container, vr::ETrackedDeviceProperty id,
                  void* data, uint32_t bytes, vr::PropertyTypeTag_t tag) {
        vr::PropertyWrite_t value{};
        value.prop = id;
        value.writeType = vr::PropertyWrite_Set;
        value.pvBuffer = data;
        value.unBufferSize = bytes;
        value.unTag = tag;
        props_->WritePropertyBatch(container, &value, 1);
    }

    template<size_t N>
    void string_property(vr::PropertyContainerHandle_t container, vr::ETrackedDeviceProperty id,
                         const char (&value)[N]) {
        property(container, id, const_cast<char*>(value), N, vr::k_unStringPropertyTag);
    }

    void bool_input(vr::VRInputComponentHandle_t handle, bool value) {
        if (handle) input_->UpdateBooleanComponent(handle, value, 0.);
    }

    void scalar_input(vr::VRInputComponentHandle_t handle, float value) {
        if (handle) input_->UpdateScalarComponent(handle, value, 0.);
    }

    RwLock lock_ = nullptr;
    uint32_t index_ = vr::k_unTrackedDeviceIndexInvalid;
    Inputs inputs_{};
    vr::DriverPose_t pose_{};
    vr::IVRServerDriverHost* host_ = nullptr;
    vr::IVRProperties* props_ = nullptr;
    vr::IVRDriverInput* input_ = nullptr;
    vr::IVRDriverLog* log_ = nullptr;
};

class Provider final : public vr::IServerTrackedDeviceProvider {
public:
    vr::EVRInitError Init(vr::IVRDriverContext* context) override {
        if (!context) return vr::VRInitError_Init_InterfaceNotFound;
        host_ = query<vr::IVRServerDriverHost>(context, vr::IVRServerDriverHost_Version);
        auto* props = query<vr::IVRProperties>(context, vr::IVRProperties_Version);
        auto* input = query<vr::IVRDriverInput>(context, vr::IVRDriverInput_Version);
        log_ = query<vr::IVRDriverLog>(context, vr::IVRDriverLog_Version);
        if (!host_ || !props || !input) return vr::VRInitError_Init_InterfaceNotFound;
        controller_.SetInterfaces(host_, props, input, log_);

        alignas(void*) unsigned char socketData[512]{};
        if (WSAStartup(0x0202, socketData) != 0) return vr::VRInitError_Driver_Failed;
        socketsStarted_ = true;
        listener_ = socket(2, 2, 17);
        const SocketAddress local{2, network_port(Port), Loopback, {}};
        unsigned long nonblocking = 1;
        const int exclusive = 1;
        if (listener_ == InvalidSocket ||
            setsockopt(listener_, 0xffff, -5, reinterpret_cast<const char*>(&exclusive), sizeof(exclusive)) ||
            bind(listener_, &local, sizeof(local)) ||
            ioctlsocket(listener_, static_cast<long>(0x8004667e), &nonblocking)) {
            if (log_) log_->Log("CF20 could not bind UDP loopback port 47620.");
            Cleanup();
            return vr::VRInitError_Driver_Failed;
        }
        if (log_) log_->Log("CF20 Vive driver listening on 127.0.0.1:47620.");
        return vr::VRInitError_None;
    }

    void Cleanup() override {
        controller_.Deactivate();
        if (listener_ != InvalidSocket) {
            closesocket(listener_);
            listener_ = InvalidSocket;
        }
        if (socketsStarted_) {
            WSACleanup();
            socketsStarted_ = false;
        }
        arrived_ = false;
        announced_ = false;
        wasActive_ = false;
        aligned_ = false;
        nextTry_ = 0;
        lastReply_ = 0;
        backX_ = 0;
        backZ_ = 1;
    }

    const char* const* GetInterfaceVersions() override { return vr::k_InterfaceVersions; }
    bool ShouldBlockStandbyMode() override { return false; }
    void EnterStandby() override {}
    void LeaveStandby() override {}

    void RunFrame() override {
        if (listener_ == InvalidSocket) return;
        const uint64_t now = GetTickCount64();
        const bool received = receive(now);
        const bool active = arrived_ && (frame_.flags & Active) && now - lastFrame_ <= 800;
        if (active && !announced_ && now >= nextTry_) {
            nextTry_ = now + 1000;
            announced_ = host_->TrackedDeviceAdded(Serial, vr::TrackedDeviceClass_Controller, &controller_);
        }

        bool device = false;
        bool tracking = false;
        if (active && announced_) {
            const vr::DriverPose_t pose = make_pose();
            device = controller_.Update(pose, &frame_);
            tracking = device && pose.poseIsValid;
        } else if (wasActive_ && announced_) {
            controller_.Update(empty_pose(), nullptr);
            aligned_ = false;
        }
        wasActive_ = active;
        if (received && (lastReply_ == 0 || now - lastReply_ >= 150)) {
            const Reply reply{{'C', '2', '0', 'A'}, 1,
                static_cast<uint8_t>((device ? 1 : 0) | (tracking ? 2 : 0)),
                0, frame_.session, frame_.sequence};
            sendto(listener_, reinterpret_cast<const char*>(&reply), sizeof(reply), 0, &sender_, sizeof(sender_));
            lastReply_ = now;
        }
    }

private:
    bool receive(uint64_t now) {
        bool received = false;
        for (int i = 0; i < 64; ++i) {
            char packet[80];
            SocketAddress source{};
            int bytes = sizeof(source);
            const int length = recvfrom(listener_, packet, sizeof(packet), 0, &source, &bytes);
            if (length < 0) break;
            if (length != sizeof(Frame) || source.ipv4 != Loopback) continue;
            Frame next{};
            memcpy(&next, packet, sizeof(next));
            if (next.magic[0] != 'C' || next.magic[1] != 'F' || next.magic[2] != '2' ||
                next.magic[3] != '0' || next.version != 1 || (next.flags & ~7) ||
                !next.session || next.reserved ||
                !(next.touchX >= -1.f && next.touchX <= 1.f && next.touchY >= -1.f && next.touchY <= 1.f)) continue;
            if (arrived_ && next.session == frame_.session) {
                const uint32_t advance = next.sequence - frame_.sequence;
                if (!advance || advance >= 0x80000000u) continue;
            } else {
                aligned_ = false;
                lastReply_ = 0;
            }
            frame_ = next;
            sender_ = source;
            arrived_ = true;
            lastFrame_ = now;
            received = true;
        }
        return received;
    }

    vr::DriverPose_t make_pose() {
        vr::DriverPose_t pose = empty_pose();
        pose.deviceIsConnected = true;
        pose.result = vr::TrackingResult_Running_OutOfRange;

        const double w = frame_.w, x = frame_.x, y = frame_.y, z = frame_.z;
        const double lengthSquared = w*w + x*x + y*y + z*z;
        if (!(frame_.flags & HasPose) || !(lengthSquared > 0.2 && lengthSquared < 2.5)) return pose;

        vr::TrackedDevicePose_t hmd{};
        host_->GetRawTrackedDevicePoses(0, &hmd, 1);
        if (!hmd.bDeviceIsConnected || !hmd.bPoseIsValid) return pose;
        const auto& m = hmd.mDeviceToAbsoluteTracking.m;
        const double horizontal = m[0][2]*m[0][2] + m[2][2]*m[2][2];
        if (horizontal > 0.001 && horizontal < 1.1) {
            const double inverse = 1.0 / __builtin_sqrt(horizontal);
            backX_ = m[0][2] * inverse;
            backZ_ = m[2][2] * inverse;
        }
        if (!aligned_ || recenter_ != frame_.recenter) {
            const double cosine = backZ_ < -1 ? -1 : backZ_ > 1 ? 1 : backZ_;
            headingW_ = __builtin_sqrt((1 + cosine) * 0.5);
            headingY_ = __builtin_sqrt((1 - cosine) * 0.5) * (backX_ < 0 ? -1 : 1);
            recenter_ = frame_.recenter;
            aligned_ = true;
        }

        // Estimate a right-hand anchor from the active headset's horizontal heading.
        pose.vecPosition[0] = m[0][3] + 0.23 * backZ_ - 0.34 * backX_;
        pose.vecPosition[1] = m[1][3] - 0.22;
        pose.vecPosition[2] = m[2][3] - 0.23 * backX_ - 0.34 * backZ_;
        const double inverse = 1.0 / __builtin_sqrt(lengthSquared);
        pose.qRotation = {(headingW_*w - headingY_*y) * inverse, (headingW_*x + headingY_*z) * inverse,
                          (headingW_*y + headingY_*w) * inverse, (headingW_*z - headingY_*x) * inverse};
        pose.result = vr::TrackingResult_Running_OK;
        pose.poseIsValid = true;
        return pose;
    }

    Controller controller_{};
    vr::IVRServerDriverHost* host_ = nullptr;
    vr::IVRDriverLog* log_ = nullptr;
    Socket listener_ = InvalidSocket;
    SocketAddress sender_{};
    Frame frame_{};
    bool socketsStarted_ = false, arrived_ = false, announced_ = false;
    bool wasActive_ = false, aligned_ = false;
    uint32_t recenter_ = 0;
    uint64_t nextTry_ = 0, lastFrame_ = 0, lastReply_ = 0;
    double backX_ = 0, backZ_ = 1, headingW_ = 1, headingY_ = 0;
};

constinit Provider provider;
} // namespace

extern "C" __declspec(dllexport) void* HmdDriverFactory(const char* interfaceName, int* error) {
    if (same_string(interfaceName, vr::IServerTrackedDeviceProvider_Version)) {
        if (error) *error = vr::VRInitError_None;
        return &provider;
    }
    if (error) *error = vr::VRInitError_Init_InterfaceNotFound;
    return nullptr;
}
