import AVFoundation
import CoreAudio
import CoreMedia
import Foundation
import Speech

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

func normalizedSpeech(_ value: String) -> String {
    value.folding(options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive], locale: nil)
        .replacingOccurrences(of: "[^\\p{L}\\p{N}]+", with: " ", options: .regularExpression)
        .trimmingCharacters(in: .whitespaces)
}

struct WakePhrase {
    let name: String
    let normalized: String
    let usesWordBoundaries: Bool

    init(_ name: String) {
        self.name = name
        normalized = normalizedSpeech(name)
        usesWordBoundaries = normalized.range(of: "^[a-z0-9 ]+$", options: .regularExpression) != nil
    }

    func matches(_ transcript: String) -> Bool {
        guard !normalized.isEmpty else { return false }
        let text = normalizedSpeech(transcript)
        if usesWordBoundaries {
            return " \(text) ".contains(" \(normalized) ")
        }
        return text.replacingOccurrences(of: " ", with: "")
            .contains(normalized.replacingOccurrences(of: " ", with: ""))
    }
}

struct InputDeviceInfo: Codable, Equatable {
    let id: UInt32
    let uid: String?
    let name: String
    let transport: String
    let isDefault: Bool
    let isAlive: Bool
    let inputChannels: Int
    let isMuted: Bool

    enum CodingKeys: String, CodingKey {
        case id, uid, name, transport, isDefault, isAlive, inputChannels, isMuted
    }

    init(
        id: UInt32,
        uid: String? = nil,
        name: String,
        transport: String,
        isDefault: Bool = false,
        isAlive: Bool = true,
        inputChannels: Int = 1,
        isMuted: Bool = false
    ) {
        self.id = id
        self.uid = uid
        self.name = name
        self.transport = transport
        self.isDefault = isDefault
        self.isAlive = isAlive
        self.inputChannels = inputChannels
        self.isMuted = isMuted
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(UInt32.self, forKey: .id)
        uid = try container.decodeIfPresent(String.self, forKey: .uid)
        name = try container.decode(String.self, forKey: .name)
        transport = try container.decode(String.self, forKey: .transport)
        isDefault = try container.decodeIfPresent(Bool.self, forKey: .isDefault) ?? false
        isAlive = try container.decodeIfPresent(Bool.self, forKey: .isAlive) ?? true
        inputChannels = try container.decodeIfPresent(Int.self, forKey: .inputChannels) ?? 1
        isMuted = try container.decodeIfPresent(Bool.self, forKey: .isMuted) ?? false
    }
}

private let continuityWiredTransport: UInt32 = 0x63637764    // 'ccwd'
private let continuityWirelessTransport: UInt32 = 0x6363776C // 'ccwl'

func isBluetoothTransport(_ transport: String) -> Bool {
    transport == "bluetooth" || transport == "bluetooth-le"
}

private let safeFallbackTier2Transports: Set<String> = [
    "usb",
    "thunderbolt",
    "firewire",
    "pci",
    "displayport",
    "hdmi",
    "avb",
]

func transportLabel(_ transport: UInt32) -> String {
    switch transport {
    case kAudioDeviceTransportTypeBluetooth:
        return "bluetooth"
    case kAudioDeviceTransportTypeBluetoothLE:
        return "bluetooth-le"
    case kAudioDeviceTransportTypeBuiltIn:
        return "builtin"
    case kAudioDeviceTransportTypeUSB:
        return "usb"
    case kAudioDeviceTransportTypeThunderbolt:
        return "thunderbolt"
    case kAudioDeviceTransportTypeFireWire:
        return "firewire"
    case kAudioDeviceTransportTypePCI:
        return "pci"
    case kAudioDeviceTransportTypeDisplayPort:
        return "displayport"
    case kAudioDeviceTransportTypeHDMI:
        return "hdmi"
    case kAudioDeviceTransportTypeAVB:
        return "avb"
    case continuityWiredTransport, continuityWirelessTransport:
        return "continuity"
    case kAudioDeviceTransportTypeVirtual:
        return "virtual"
    case kAudioDeviceTransportTypeAggregate:
        return "aggregate"
    case kAudioDeviceTransportTypeAirPlay:
        return "airplay"
    default:
        return "unknown"
    }
}

func selectPreferredInputDevice(from devices: [InputDeviceInfo], avoidBluetooth: Bool) -> InputDeviceInfo? {
    let available = devices.filter { $0.isAlive && $0.inputChannels > 0 }
    guard avoidBluetooth else { return nil }
    if let defaultDevice = available.first(where: { $0.isDefault }),
       !isBluetoothTransport(defaultDevice.transport) {
        return nil
    }
    if let builtIn = available.first(where: { !$0.isMuted && $0.transport == "builtin" }) {
        return builtIn
    }
    if let local = available.first(where: { !$0.isMuted && safeFallbackTier2Transports.contains($0.transport) }) {
        return local
    }
    return nil
}

private func audioDeviceUInt32Property(
    _ objectID: AudioObjectID,
    selector: AudioObjectPropertySelector,
    scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal,
    element: AudioObjectPropertyElement = kAudioObjectPropertyElementMain,
    defaultValue: UInt32 = 0
) -> (OSStatus, UInt32) {
    var address = AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: element)
    var value = defaultValue
    var size = UInt32(MemoryLayout<UInt32>.size)
    let status = AudioObjectGetPropertyData(objectID, &address, 0, nil, &size, &value)
    return (status, value)
}

func defaultInputDeviceID() -> AudioDeviceID? {
    let (status, deviceID) = audioDeviceUInt32Property(
        AudioObjectID(kAudioObjectSystemObject),
        selector: kAudioHardwarePropertyDefaultInputDevice,
        defaultValue: UInt32(kAudioObjectUnknown)
    )
    guard status == noErr, deviceID != kAudioObjectUnknown else { return nil }
    return deviceID
}

private func deviceStringProperty(_ deviceID: AudioDeviceID, selector: AudioObjectPropertySelector) -> String? {
    var address = AudioObjectPropertyAddress(
        mSelector: selector,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    var rawName: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    let status = withUnsafeMutablePointer(to: &rawName) { ptr in
        AudioObjectGetPropertyData(deviceID, &address, 0, nil, &size, ptr)
    }
    guard status == noErr, let cfString = rawName?.takeRetainedValue() else { return nil }
    return cfString as String
}

private func isDeviceAlive(_ deviceID: AudioDeviceID) -> Bool {
    let (status, alive) = audioDeviceUInt32Property(
        deviceID,
        selector: kAudioDevicePropertyDeviceIsAlive
    )
    return status == noErr && alive != 0
}

private func isInputMuted(_ deviceID: AudioDeviceID) -> Bool {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyMute,
        mScope: kAudioDevicePropertyScopeInput,
        mElement: kAudioObjectPropertyElementMain
    )
    guard AudioObjectHasProperty(deviceID, &address) else { return false }
    let (status, muted) = audioDeviceUInt32Property(
        deviceID,
        selector: kAudioDevicePropertyMute,
        scope: kAudioDevicePropertyScopeInput
    )
    return status == noErr && muted != 0
}

private func inputChannelCount(_ deviceID: AudioDeviceID) -> Int {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyStreamConfiguration,
        mScope: kAudioDevicePropertyScopeInput,
        mElement: kAudioObjectPropertyElementMain
    )
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(deviceID, &address, 0, nil, &size) == noErr,
          size >= UInt32(MemoryLayout<AudioBufferList>.size) else {
        return 0
    }
    let raw = UnsafeMutableRawPointer.allocate(
        byteCount: Int(size),
        alignment: MemoryLayout<AudioBufferList>.alignment
    )
    defer { raw.deallocate() }
    guard AudioObjectGetPropertyData(deviceID, &address, 0, nil, &size, raw) == noErr else {
        return 0
    }
    let bufferListPtr = raw.assumingMemoryBound(to: AudioBufferList.self)
    return UnsafeMutableAudioBufferListPointer(bufferListPtr).reduce(0) { $0 + Int($1.mNumberChannels) }
}

func listInputDevices() -> [InputDeviceInfo] {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyDevices,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size) == noErr,
          size > 0 else {
        return []
    }
    let count = Int(size) / MemoryLayout<AudioDeviceID>.size
    var deviceIDs = [AudioDeviceID](repeating: kAudioObjectUnknown, count: count)
    guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &deviceIDs) == noErr else {
        return []
    }
    let defaultID = defaultInputDeviceID()
    return deviceIDs.compactMap { deviceID in
        let channels = inputChannelCount(deviceID)
        guard channels > 0 else { return nil }
        let (_, transportCode) = audioDeviceUInt32Property(
            deviceID,
            selector: kAudioDevicePropertyTransportType,
            defaultValue: UInt32(kAudioDeviceTransportTypeUnknown)
        )
        return InputDeviceInfo(
            id: deviceID,
            uid: deviceStringProperty(deviceID, selector: kAudioDevicePropertyDeviceUID),
            name: deviceStringProperty(deviceID, selector: kAudioObjectPropertyName) ?? "Device \(deviceID)",
            transport: transportLabel(transportCode),
            isDefault: deviceID == defaultID,
            isAlive: isDeviceAlive(deviceID),
            inputChannels: channels,
            isMuted: isInputMuted(deviceID)
        )
    }
}

private struct InputDiagnosticPayload: Codable {
    let deviceId: UInt32
    let name: String
    let transport: String
    let avoidedBluetooth: Bool
    let fallbackToDefault: Bool
}

private func emitJSON<T: Encodable>(_ value: T, prefix: String = "") {
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    guard let data = try? encoder.encode(value),
          let text = String(data: data, encoding: .utf8) else { return }
    print(prefix + text)
    fflush(stdout)
}

final class WakeListener: NSObject, AVCaptureAudioDataOutputSampleBufferDelegate {
    private let recognizer: SFSpeechRecognizer
    private let phrase: WakePhrase
    private let avoidBluetooth: Bool
    private let audioQueue = DispatchQueue(label: "com.boxagent.wake.audio")
    private let requestLock = NSLock()
    private var captureSession: AVCaptureSession?
    private var audioOutput: AVCaptureAudioDataOutput?
    private var activeRequest: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var restart: Timer?
    private var deviceChangeTimer: Timer?
    private var runtimeErrorObserver: NSObjectProtocol?
    private var generation = 0
    private var activeDeviceID: AudioDeviceID?
    private var activeDeviceUID: String?
    private var audioListenersInstalled = false
    private var defaultInputListener: AudioObjectPropertyListenerBlock?
    private var devicesListener: AudioObjectPropertyListenerBlock?

    init(recognizer: SFSpeechRecognizer, phrase: WakePhrase, avoidBluetooth: Bool) {
        self.recognizer = recognizer
        self.phrase = phrase
        self.avoidBluetooth = avoidBluetooth
        super.init()
    }

    func start() {
        installAudioDeviceListenersIfNeeded()
        configureCaptureSession()
        restartRecognitionTask()
    }

    func captureOutput(
        _ output: AVCaptureOutput,
        didOutput sampleBuffer: CMSampleBuffer,
        from connection: AVCaptureConnection
    ) {
        requestLock.lock()
        let request = activeRequest
        requestLock.unlock()
        request?.appendAudioSampleBuffer(sampleBuffer)
    }

    private func installAudioDeviceListenersIfNeeded() {
        guard !audioListenersInstalled else { return }
        audioListenersInstalled = true
        let systemObject = AudioObjectID(kAudioObjectSystemObject)
        let defaultBlock: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
            self?.scheduleDeviceReevaluation(forceRestart: false)
        }
        let devicesBlock: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
            self?.scheduleDeviceReevaluation(forceRestart: false)
        }
        var defaultAddr = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultInputDevice,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var devicesAddr = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDevices,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        if AudioObjectAddPropertyListenerBlock(systemObject, &defaultAddr, DispatchQueue.main, defaultBlock) == noErr {
            defaultInputListener = defaultBlock
        }
        if AudioObjectAddPropertyListenerBlock(systemObject, &devicesAddr, DispatchQueue.main, devicesBlock) == noErr {
            devicesListener = devicesBlock
        }
    }

    private func scheduleDeviceReevaluation(forceRestart: Bool) {
        deviceChangeTimer?.invalidate()
        deviceChangeTimer = Timer.scheduledTimer(withTimeInterval: 0.35, repeats: false) { [weak self] _ in
            guard let self else { return }
            let devices = listInputDevices()
            let preferred = selectPreferredInputDevice(from: devices, avoidBluetooth: self.avoidBluetooth)
            let desiredID = preferred?.id ?? defaultInputDeviceID()
            let sessionRunning = self.captureSession?.isRunning == true
            if forceRestart || !sessionRunning || desiredID != self.activeDeviceID {
                self.configureCaptureSession()
                self.restartRecognitionTask()
            }
        }
    }

    private func teardownCaptureSession() {
        if let runtimeErrorObserver {
            NotificationCenter.default.removeObserver(runtimeErrorObserver)
            self.runtimeErrorObserver = nil
        }
        audioOutput?.setSampleBufferDelegate(nil, queue: nil)
        audioOutput = nil
        if let session = captureSession {
            session.stopRunning()
            captureSession = nil
        }
    }

    private func buildCaptureSession(captureDevice: AVCaptureDevice) -> (AVCaptureSession, AVCaptureAudioDataOutput)? {
        let session = AVCaptureSession()
        do {
            let input = try AVCaptureDeviceInput(device: captureDevice)
            let output = AVCaptureAudioDataOutput()
            session.beginConfiguration()
            guard session.canAddInput(input), session.canAddOutput(output) else {
                session.commitConfiguration()
                return nil
            }
            session.addInput(input)
            session.addOutput(output)
            output.setSampleBufferDelegate(self, queue: audioQueue)
            session.commitConfiguration()
            session.startRunning()
            guard session.isRunning else {
                output.setSampleBufferDelegate(nil, queue: nil)
                return nil
            }
            return (session, output)
        } catch {
            return nil
        }
    }

    private func resolveCaptureDevice(for info: InputDeviceInfo?) -> AVCaptureDevice? {
        if let uid = info?.uid, let device = AVCaptureDevice(uniqueID: uid) {
            return device
        }
        return nil
    }

    private func configureCaptureSession() {
        teardownCaptureSession()

        let devices = listInputDevices()
        let defaultDevice = devices.first(where: { $0.isDefault })
        let preferred = selectPreferredInputDevice(from: devices, avoidBluetooth: avoidBluetooth)

        var built: (AVCaptureSession, AVCaptureAudioDataOutput)?
        var fallbackToDefault = false
        var effectiveDeviceInfo = preferred ?? defaultDevice

        if let preferred {
            if let captureDevice = resolveCaptureDevice(for: preferred) {
                built = buildCaptureSession(captureDevice: captureDevice)
            }
            if built == nil {
                fallbackToDefault = true
                effectiveDeviceInfo = defaultDevice
            }
        }

        if built == nil {
            let defaultCapture = resolveCaptureDevice(for: defaultDevice) ?? AVCaptureDevice.default(for: .audio)
            if let defaultCapture {
                built = buildCaptureSession(captureDevice: defaultCapture)
                if effectiveDeviceInfo == nil {
                    effectiveDeviceInfo = devices.first(where: { $0.uid == defaultCapture.uniqueID })
                }
            }
        }

        guard let (session, output) = built else {
            fail("无法启动麦克风")
        }

        captureSession = session
        audioOutput = output
        activeDeviceID = effectiveDeviceInfo?.id ?? defaultInputDeviceID()
        activeDeviceUID = effectiveDeviceInfo?.uid

        runtimeErrorObserver = NotificationCenter.default.addObserver(
            forName: AVCaptureSession.runtimeErrorNotification,
            object: session,
            queue: .main
        ) { [weak self] _ in
            self?.scheduleDeviceReevaluation(forceRestart: true)
        }

        let avoided = preferred != nil && !fallbackToDefault && isBluetoothTransport(defaultDevice?.transport ?? "")
        emitJSON(
            InputDiagnosticPayload(
                deviceId: effectiveDeviceInfo?.id ?? activeDeviceID ?? 0,
                name: effectiveDeviceInfo?.name ?? "default",
                transport: effectiveDeviceInfo?.transport ?? "unknown",
                avoidedBluetooth: avoided,
                fallbackToDefault: fallbackToDefault
            ),
            prefix: "input:"
        )
    }

    private func restartRecognitionTask() {
        restart?.invalidate()
        generation += 1
        let current = generation

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition = true
        request.shouldReportPartialResults = true
        request.contextualStrings = [phrase.name]

        requestLock.lock()
        let oldRequest = activeRequest
        activeRequest = request
        requestLock.unlock()

        oldRequest?.endAudio()
        task?.cancel()

        task = recognizer.recognitionTask(with: request) { [weak self] result, error in
            DispatchQueue.main.async {
                guard let self, self.generation == current else { return }
                if let result {
                    let text = result.bestTranscription.formattedString
                    if self.phrase.matches(text) {
                        print("wake")
                        fflush(stdout)
                        exit(0)
                    }
                    if result.isFinal { self.scheduleRestart(after: 0.1) }
                } else if error != nil {
                    self.scheduleRestart(after: 2)
                }
            }
        }
        scheduleRestart(after: 50)
    }

    private func scheduleRestart(after delay: TimeInterval) {
        restart?.invalidate()
        restart = Timer.scheduledTimer(withTimeInterval: delay, repeats: false) { [weak self] _ in
            self?.restartRecognitionTask()
        }
    }
}

private struct DescribeInputOutput: Codable {
    let defaultDevice: InputDeviceInfo?
    let selectedDevice: InputDeviceInfo?
    let avoidedBluetooth: Bool
    let devices: [InputDeviceInfo]
}

private struct SelectInputRequest: Codable {
    let devices: [InputDeviceInfo]
    let avoidBluetooth: Bool?
}

private struct SelectInputOutput: Codable {
    let selectedId: UInt32?
    let selectedName: String?
    let avoidedBluetooth: Bool

    enum CodingKeys: String, CodingKey {
        case selectedId, selectedName, avoidedBluetooth
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        if let selectedId {
            try container.encode(selectedId, forKey: .selectedId)
        } else {
            try container.encodeNil(forKey: .selectedId)
        }
        if let selectedName {
            try container.encode(selectedName, forKey: .selectedName)
        } else {
            try container.encodeNil(forKey: .selectedName)
        }
        try container.encode(avoidedBluetooth, forKey: .avoidedBluetooth)
    }
}

let args = Array(CommandLine.arguments.dropFirst())
func reportSpeechPermission(_ status: SFSpeechRecognizerAuthorizationStatus) -> Never {
    let value: String
    switch status {
    case .authorized: value = "granted"
    case .denied: value = "denied"
    case .restricted: value = "restricted"
    case .notDetermined: value = "not-determined"
    @unknown default: value = "unavailable"
    }
    print(value)
    fflush(stdout)
    exit(0)
}
if args.first == "--speech-status" {
    reportSpeechPermission(SFSpeechRecognizer.authorizationStatus())
}
if args.first == "--request-speech" {
    let status = SFSpeechRecognizer.authorizationStatus()
    if status != .notDetermined { reportSpeechPermission(status) }
    SFSpeechRecognizer.requestAuthorization { reportSpeechPermission($0) }
    RunLoop.main.run()
    exit(0)
}
if args.first == "--describe-input" {
    let avoidBluetooth = !args.contains("--allow-bluetooth-input")
    let devices = listInputDevices()
    let defaultDevice = devices.first(where: { $0.isDefault })
    let selectedDevice = selectPreferredInputDevice(from: devices, avoidBluetooth: avoidBluetooth)
    let avoided = selectedDevice != nil && isBluetoothTransport(defaultDevice?.transport ?? "")
    emitJSON(DescribeInputOutput(
        defaultDevice: defaultDevice,
        selectedDevice: selectedDevice,
        avoidedBluetooth: avoided,
        devices: devices
    ))
    exit(0)
}
if args.first == "--select-input-json" {
    let inputData = FileHandle.standardInput.readDataToEndOfFile()
    guard let request = try? JSONDecoder().decode(SelectInputRequest.self, from: inputData) else {
        fail("无效的输入设备描述 JSON")
    }
    let avoidBluetooth = request.avoidBluetooth ?? true
    let defaultDevice = request.devices.first(where: { $0.isAlive && $0.inputChannels > 0 && $0.isDefault })
    let selected = selectPreferredInputDevice(from: request.devices, avoidBluetooth: avoidBluetooth)
    let avoided = selected != nil && isBluetoothTransport(defaultDevice?.transport ?? "")
    emitJSON(SelectInputOutput(
        selectedId: selected?.id,
        selectedName: selected?.name,
        avoidedBluetooth: avoided
    ))
    exit(0)
}

var avoidBluetooth = true
var phraseArgs: [String] = []
for arg in args {
    if arg == "--allow-bluetooth-input" {
        avoidBluetooth = false
    } else {
        phraseArgs.append(arg)
    }
}

let phrase = WakePhrase(phraseArgs.first ?? "")
guard !phrase.normalized.isEmpty else { fail("角色名称不能为空") }
let locales = phrase.usesWordBoundaries ? ["en-US", "zh-CN"] : ["zh-CN"]
guard let recognizer = locales.lazy
    .compactMap({ SFSpeechRecognizer(locale: Locale(identifier: $0)) })
    .first(where: { $0.supportsOnDeviceRecognition }) else {
    fail("本机离线语音识别不可用，请检查 macOS 听写语言设置")
}
let listener = WakeListener(recognizer: recognizer, phrase: phrase, avoidBluetooth: avoidBluetooth)
SFSpeechRecognizer.requestAuthorization { status in
    guard status == .authorized else { fail("请在系统设置中允许 BoxAgent 使用语音识别") }
    AVCaptureDevice.requestAccess(for: .audio) { granted in
        guard granted else { fail("请在系统设置中允许 BoxAgent 使用麦克风") }
        DispatchQueue.main.async { listener.start() }
    }
}
RunLoop.main.run()
