// Copyright (C) 2026 TwinChoice
// SPDX-License-Identifier: GPL-3.0-or-later
// macOS trial: the on-screen windows front to back with owner, window level and size, and the active application.
import AppKit

print("active application: \(NSWorkspace.shared.frontmostApplication?.localizedName ?? "none")")
let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
for window in windows {
    let owner = window[kCGWindowOwnerName as String] as? String ?? "?"
    let level = window[kCGWindowLayer as String] as? Int ?? -1
    let bounds = window[kCGWindowBounds as String] as? [String: Any] ?? [:]
    if level < 20 { print("level \(level)  \(owner)  \(bounds["Width"] ?? 0)x\(bounds["Height"] ?? 0)") }
}
