// Copyright (C) 2026 TwinChoice
// SPDX-License-Identifier: GPL-3.0-or-later
// The Mac's pw-record and pw-dump.
//   recorder list                  input devices as JSON
//   recorder record UID SECONDS    raw 16 kHz mono s16 from that device (or "default") to stdout until stdin closes
import AVFoundation
import CoreAudio
import Foundation

func say(_ text: String) { FileHandle.standardError.write((text + "\n").data(using: .utf8)!) }

func address(_ selector: AudioObjectPropertySelector,
             _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}

func devices() -> [AudioDeviceID] {
    var property = address(kAudioHardwarePropertyDevices)
    var size: UInt32 = 0
    let system = AudioObjectID(kAudioObjectSystemObject)
    guard AudioObjectGetPropertyDataSize(system, &property, 0, nil, &size) == noErr else { return [] }
    var found = [AudioDeviceID](repeating: 0, count: Int(size) / MemoryLayout<AudioDeviceID>.size)
    guard AudioObjectGetPropertyData(system, &property, 0, nil, &size, &found) == noErr else { return [] }
    return found
}

func hasInput(_ device: AudioDeviceID) -> Bool {
    var property = address(kAudioDevicePropertyStreams, kAudioDevicePropertyScopeInput)
    var size: UInt32 = 0
    return AudioObjectGetPropertyDataSize(device, &property, 0, nil, &size) == noErr && size > 0
}

func string(_ device: AudioDeviceID, _ selector: AudioObjectPropertySelector) -> String? {
    var property = address(selector)
    var value: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    guard AudioObjectGetPropertyData(device, &property, 0, nil, &size, &value) == noErr, let text = value else { return nil }
    return text.takeRetainedValue() as String
}

func number(_ device: AudioDeviceID, _ selector: AudioObjectPropertySelector) -> UInt32 {
    var property = address(selector)
    var value: UInt32 = 0
    var size = UInt32(MemoryLayout<UInt32>.size)
    return AudioObjectGetPropertyData(device, &property, 0, nil, &size, &value) == noErr ? value : 0
}

func fourCharacters(_ code: UInt32) -> String {
    String(bytes: [24, 16, 8, 0].map { UInt8((code >> $0) & 0xff) }, encoding: .ascii) ?? ""
}

func defaultInput() -> AudioDeviceID {
    var property = address(kAudioHardwarePropertyDefaultInputDevice)
    var value: AudioDeviceID = 0
    var size = UInt32(MemoryLayout<AudioDeviceID>.size)
    _ = AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &property, 0, nil, &size, &value)
    return value
}

func list() {
    let chosen = defaultInput()
    let found: [[String: Any]] = devices().filter(hasInput).compactMap { device in
        guard let uid = string(device, kAudioDevicePropertyDeviceUID) else { return nil }
        return ["uid": uid, "name": string(device, kAudioObjectPropertyName) ?? uid,
                "transport": fourCharacters(number(device, kAudioDevicePropertyTransportType)),
                "default": device == chosen]
    }
    FileHandle.standardOutput.write(try! JSONSerialization.data(withJSONObject: found))
}

func allowed() -> Bool {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: return true
    case .notDetermined:
        let answered = DispatchSemaphore(value: 0)
        var granted = false
        AVCaptureDevice.requestAccess(for: .audio) { granted = $0; answered.signal() }
        _ = answered.wait(timeout: .now() + 120)
        return granted
    default: return false
    }
}

func record(_ uid: String, _ seconds: Double) {
    // Without this check macOS records silence for a program it refuses.
    guard allowed() else { say("microphone-denied"); exit(6) }
    // Only the chosen device: a vanished one ends the recording and never falls back to another.
    var wanted: AudioDeviceID = uid == "default" ? defaultInput() : 0
    if uid != "default" { wanted = devices().first { string($0, kAudioDevicePropertyDeviceUID) == uid } ?? 0 }
    guard wanted != 0, hasInput(wanted), let device = string(wanted, kAudioDevicePropertyDeviceUID) else {
        say("error: no such input device")
        exit(3)
    }
    var format = AudioStreamBasicDescription(
        mSampleRate: 16000, mFormatID: kAudioFormatLinearPCM,
        mFormatFlags: kLinearPCMFormatFlagIsSignedInteger | kLinearPCMFormatFlagIsPacked,
        mBytesPerPacket: 2, mFramesPerPacket: 1, mBytesPerFrame: 2, mChannelsPerFrame: 1, mBitsPerChannel: 16,
        mReserved: 0)
    var queue: AudioQueueRef?
    let write: AudioQueueInputCallback = { _, queue, buffer, _, _, _ in
        var at = buffer.pointee.mAudioData
        var left = Int(buffer.pointee.mAudioDataByteSize)
        while left > 0 {
            let written = Foundation.write(1, at, left)
            if written <= 0 { say("error: could not write the recording"); exit(5) }
            at += written
            left -= written
        }
        AudioQueueEnqueueBuffer(queue, buffer, 0, nil)
    }
    guard AudioQueueNewInput(&format, write, nil, nil, nil, 0, &queue) == noErr, let input = queue else {
        say("error: could not open the input")
        exit(4)
    }
    // the property is a CFStringRef: passed unmanaged, so Swift hands over the pointer and not its own storage
    let id = device as CFString
    var name = Unmanaged.passUnretained(id)
    guard AudioQueueSetProperty(input, kAudioQueueProperty_CurrentDevice, &name,
                                UInt32(MemoryLayout<Unmanaged<CFString>>.size)) == noErr else {
        say("error: could not select the input device")
        exit(4)
    }
    for _ in 0..<4 {
        var buffer: AudioQueueBufferRef?
        if AudioQueueAllocateBuffer(input, 1280, &buffer) == noErr, let ready = buffer {  // 40 ms
            AudioQueueEnqueueBuffer(input, ready, 0, nil)
        }
    }
    guard AudioQueueStart(input, nil) == noErr else { say("error: could not start recording"); exit(4) }
    DispatchQueue.global().async {
        var byte: UInt8 = 0
        while read(0, &byte, 1) > 0 {}
        AudioQueueStop(input, true)
        exit(0)
    }
    // The watchdog ends a recording nobody stops, and a removed device ends it at once.
    let deadline = Date(timeIntervalSinceNow: seconds)
    while Date() < deadline {
        CFRunLoopRunInMode(.defaultMode, 0.2, false)
        if number(wanted, kAudioDevicePropertyDeviceIsAlive) == 0 { say("error: the input device is gone"); exit(5) }
    }
    exit(124)
}

let arguments = CommandLine.arguments
if arguments.count == 2 && arguments[1] == "list" {
    list()
} else if arguments.count == 4 && arguments[1] == "record", let seconds = Double(arguments[3]) {
    record(arguments[2], seconds)
} else {
    say("usage: recorder list | record UID SECONDS")
    exit(2)
}
