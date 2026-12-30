// Copyright (C) 2026 TwinChoice
// SPDX-License-Identifier: GPL-3.0-or-later
// macOS trial: stands in for pw-record. Raw 16 kHz mono s16 from the default input to stdout until stdin closes.
import AVFoundation
import Foundation

func say(_ text: String) { FileHandle.standardError.write((text + "\n").data(using: .utf8)!) }

// 0 not determined, 1 restricted, 2 denied, 3 allowed
say("microphone authorization \(AVCaptureDevice.authorizationStatus(for: .audio).rawValue)")
if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
    let answered = DispatchSemaphore(value: 0)
    AVCaptureDevice.requestAccess(for: .audio) { granted in say("microphone request answered \(granted)"); answered.signal() }
    if answered.wait(timeout: .now() + 8) == .timedOut { say("microphone request unanswered: a permission window waits") }
}

let engine = AVAudioEngine()
let input = engine.inputNode
let source = input.outputFormat(forBus: 0)
guard source.sampleRate > 0, source.channelCount > 0,
      let target = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true),
      let converter = AVAudioConverter(from: source, to: target) else {
    say("no usable input device")
    exit(3)
}
input.installTap(onBus: 0, bufferSize: 1024, format: source) { buffer, _ in
    let capacity = AVAudioFrameCount(Double(buffer.frameLength) * 16000 / source.sampleRate) + 32
    guard let converted = AVAudioPCMBuffer(pcmFormat: target, frameCapacity: capacity) else { return }
    var given = false
    converter.convert(to: converted, error: nil) { _, status in
        if given { status.pointee = .noDataNow; return nil }
        given = true
        status.pointee = .haveData
        return buffer
    }
    FileHandle.standardOutput.write(Data(bytes: converted.int16ChannelData![0], count: Int(converted.frameLength) * 2))
}
do { try engine.start() } catch { say("could not start recording: \(error)"); exit(4) }
while !FileHandle.standardInput.availableData.isEmpty {}
input.removeTap(onBus: 0)
engine.stop()
