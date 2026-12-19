// Screen capture helper for the macOS backend (built on first use, see macos_capture.py).
//
// macOS can stop serving in-process screen capture to a long-used interpreter identity,
// so screenshots go through this small binary instead, via ScreenCaptureKit.
//
// Protocol, one request per line on stdin:
//   capture <displayID>
// Reply on stdout:
//   ok <width> <height>\n followed by width*height*4 bytes of BGRX pixels, or
//   err <message>\n
import CoreGraphics
import Foundation
import ScreenCaptureKit

var filters: [CGDirectDisplayID: SCContentFilter] = [:]

/// A capture this slow is stuck; the server has long since given up on it.
let captureTimeout: DispatchTimeInterval = .seconds(15)
/// Normal use stays under ~100 MB; past this something inside ScreenCaptureKit is piling up.
let footprintLimit: UInt64 = 1 << 30

func footprint() -> UInt64 {
    var info = task_vm_info_data_t()
    var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<integer_t>.size)
    let result = withUnsafeMutablePointer(to: &info) {
        $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
            task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count)
        }
    }
    return result == KERN_SUCCESS ? info.phys_footprint : 0
}

// Exit as soon as the server that started us is gone or we grow too large, even while a capture
// is stuck: otherwise stuck helpers outlive their servers and pile up until macOS runs out of memory.
let parent = getppid()
let watchdog = DispatchSource.makeTimerSource(queue: .global(qos: .utility))
watchdog.schedule(deadline: .now() + 2, repeating: 2)
watchdog.setEventHandler {
    if getppid() != parent || footprint() > footprintLimit { exit(0) }
}
watchdog.resume()

func reply(_ text: String) {
    FileHandle.standardOutput.write(text.data(using: .utf8)!)
}

func filter(for id: CGDirectDisplayID, fresh: Bool) async throws -> SCContentFilter {
    if !fresh, let cached = filters[id] { return cached }
    let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
    guard let display = content.displays.first(where: { $0.displayID == id }) else {
        throw NSError(domain: "cu-capture", code: 1, userInfo: [NSLocalizedDescriptionKey: "no display \(id)"])
    }
    let made = SCContentFilter(display: display, excludingWindows: [])
    filters[id] = made
    return made
}

func capture(_ id: CGDirectDisplayID) async throws -> CGImage {
    let mode = CGDisplayCopyDisplayMode(id)
    let config = SCStreamConfiguration()
    config.width = mode?.pixelWidth ?? Int(CGDisplayPixelsWide(id))
    config.height = mode?.pixelHeight ?? Int(CGDisplayPixelsHigh(id))
    config.showsCursor = false
    do {
        return try await SCScreenshotManager.captureImage(contentFilter: filter(for: id, fresh: false),
                                                          configuration: config)
    } catch {
        // the display set may have changed since the filter was made
        return try await SCScreenshotManager.captureImage(contentFilter: filter(for: id, fresh: true),
                                                          configuration: config)
    }
}

func pixels(_ image: CGImage) -> Data? {
    let width = image.width, height = image.height
    var data = Data(count: width * height * 4)
    let drawn = data.withUnsafeMutableBytes { raw -> Bool in
        guard let context = CGContext(
            data: raw.baseAddress, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
            space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue
        ) else { return false }
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        return true
    }
    return drawn ? data : nil
}

while let line = readLine() {
    let parts = line.split(separator: " ")
    guard parts.count == 2, parts[0] == "capture", let id = UInt32(parts[1]) else {
        reply("err bad request\n")
        fflush(stdout)
        continue
    }
    let done = DispatchSemaphore(value: 0)
    var answer: (CGImage?, String?) = (nil, nil)
    Task {
        do { answer = (try await capture(id), nil) } catch { answer = (nil, error.localizedDescription) }
        done.signal()
    }
    if done.wait(timeout: .now() + captureTimeout) == .timedOut {
        reply("err capture timed out\n")
        fflush(stdout)
        exit(1)
    }
    if let image = answer.0, let data = pixels(image) {
        reply("ok \(image.width) \(image.height)\n")
        FileHandle.standardOutput.write(data)
    } else {
        reply("err \((answer.1 ?? "capture failed").replacingOccurrences(of: "\n", with: " "))\n")
    }
    fflush(stdout)
}
