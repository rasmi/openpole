// Times the PTP test firmware (ptp/ptptest.c) through ImageCaptureCore, the framework an
// iPhone or iPad app would use, on a Mac. hw/ptp_try.py builds and runs it:
//
//     swiftc -O -swift-version 5 hw/ptp_try.swift -o build/ptp_try
//     build/ptp_try [frames]          # default 10 full frames (1280 x 960 bytes each)
//
// It finds the camera (USB 1209:xxxx, still-image class), opens a session, then sends:
// GetDeviceInfo; a 4 KB TestFrame; `frames` full-size TestFrames, timed one by one, each
// checked for length and packet counters; and GetLog, to show what macOS itself sent the
// camera. Every step prints one JSON line. Exit status 0 if everything checked out.
import Foundation
import ImageCaptureCore

let frameCount = Int(CommandLine.arguments.dropFirst().first ?? "10") ?? 10
let frameBytes = 1280 * 960
let opGetDeviceInfo: UInt16 = 0x1001, opTestFrame: UInt16 = 0x9001, opGetLog: UInt16 = 0x9002
let t0 = Date()
var failed = false

func emit(_ step: String, _ fields: [String: Any]) {
    var f = fields
    f["step"] = step
    f["t"] = (Date().timeIntervalSince(t0) * 1000).rounded() / 1000
    if let d = try? JSONSerialization.data(withJSONObject: f, options: [.sortedKeys]),
       let s = String(data: d, encoding: .utf8) {
        print(s)
        fflush(stdout)
    }
}

func le16(_ d: Data, _ at: Int) -> Int {
    let b = [UInt8](d[d.startIndex + at ..< d.startIndex + at + 2])
    return Int(b[0]) | Int(b[1]) << 8
}

func le32(_ d: Data, _ at: Int) -> Int {
    let b = [UInt8](d[d.startIndex + at ..< d.startIndex + at + 4])
    return Int(b[0]) | Int(b[1]) << 8 | Int(b[2]) << 16 | Int(b[3]) << 24
}

/// A PTP command container. ImageCaptureCore fills in the transaction ID.
func command(_ code: UInt16, _ params: [UInt32] = []) -> Data {
    var d = Data()
    func put32(_ v: UInt32) { withUnsafeBytes(of: v.littleEndian) { d.append(contentsOf: $0) } }
    func put16(_ v: UInt16) { withUnsafeBytes(of: v.littleEndian) { d.append(contentsOf: $0) } }
    put32(UInt32(12 + 4 * params.count))
    put16(1)
    put16(code)
    put32(0)
    params.forEach(put32)
    return d
}

/// The response container's code and parameters.
func response(_ r: Data) -> (code: Int, params: [Int])? {
    guard r.count >= 12, le16(r, 4) == 3 else { return nil }
    let n = (min(le32(r, 0), r.count) - 12) / 4
    return (le16(r, 6), (0 ..< n).map { le32(r, 12 + 4 * $0) })
}

/// The data phase's payload: ImageCaptureCore may or may not keep the container header.
func payload(_ d: Data, code: UInt16) -> (Data, Bool) {
    if d.count >= 12, le32(d, 0) == d.count, le16(d, 4) == 2, le16(d, 6) == Int(code) {
        return (d.subdata(in: d.startIndex + 12 ..< d.endIndex), true)
    }
    return (d, false)
}

/// Packets whose counter is wrong. Packet k's counter sits at payload offset 512 k - 12
/// (packet 0's right after the header, at payload offset 0).
func counterErrors(_ p: Data) -> [Int] {
    var bad: [Int] = []
    var k = 0
    while true {
        let off = k == 0 ? 0 : 512 * k - 12
        if off + 4 > p.count { break }
        if le32(p, off) != k { bad.append(k) }
        k += 1
    }
    return bad
}

final class Runner: NSObject, ICDeviceBrowserDelegate, ICCameraDeviceDelegate {
    let browser = ICDeviceBrowser()
    var camera: ICCameraDevice?
    var started = false

    func start() {
        browser.delegate = self
        browser.browsedDeviceTypeMask = ICDeviceTypeMask(
            rawValue: ICDeviceTypeMask.camera.rawValue | ICDeviceLocationTypeMask.local.rawValue)!
        browser.start()
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) {
            if self.camera == nil {
                emit("no_camera", ["note": "no 1209:xxxx camera appeared in 30 s"])
                exit(2)
            }
        }
    }

    func send(_ cam: ICCameraDevice, _ cmd: Data) async -> (data: Data, response: Data, error: String?) {
        await withCheckedContinuation { cont in
            cam.requestSendPTPCommand(cmd, outData: nil) { data, response, error in
                cont.resume(returning: (data, response, error.map { "\($0)" }))
            }
        }
    }

    func run(_ cam: ICCameraDevice) async {
        // GetDeviceInfo: does our dataset come through?
        var r = await send(cam, command(opGetDeviceInfo))
        let (info, hadHeader) = payload(r.data, code: opGetDeviceInfo)
        emit("device_info", ["bytes": r.data.count, "header_kept": hadHeader,
                             "response": response(r.response)?.code ?? -1,
                             "error": r.error ?? NSNull(),
                             "head": info.prefix(16).map { String(format: "%02x", $0) }.joined(separator: " ")])
        if response(r.response)?.code != 0x2001 { failed = true }

        // A small TestFrame first, then full frames, timed.
        r = await send(cam, command(opTestFrame, [4096]))
        let (small, _) = payload(r.data, code: opTestFrame)
        emit("test_frame_4k", ["bytes": small.count, "response": response(r.response)?.code ?? -1,
                               "counter_errors": counterErrors(small).count, "error": r.error ?? NSNull()])
        if small.count != 4096 || !counterErrors(small).isEmpty { failed = true }

        var times: [Double] = []
        for i in 0 ..< frameCount {
            let s = Date()
            r = await send(cam, command(opTestFrame, [UInt32(frameBytes)]))
            let dt = Date().timeIntervalSince(s)
            let (p, _) = payload(r.data, code: opTestFrame)
            let bad = counterErrors(p)
            let resp = response(r.response)
            times.append(dt)
            emit("test_frame", ["i": i, "bytes": p.count, "ms": (dt * 10000).rounded() / 10,
                                "mb_per_s": ((Double(p.count) / dt / 1e6) * 100).rounded() / 100,
                                "response": resp?.code ?? -1, "packets": resp?.params.first ?? -1,
                                "counter_errors": bad.count, "error": r.error ?? NSNull()])
            if p.count != frameBytes || !bad.isEmpty || resp?.code != 0x2001 { failed = true }
        }
        if !times.isEmpty {
            let sorted = times.sorted()
            emit("frames", ["n": times.count, "median_ms": (sorted[sorted.count / 2] * 10000).rounded() / 10,
                            "best_ms": (sorted[0] * 10000).rounded() / 10,
                            "median_mb_per_s": ((Double(frameBytes) / sorted[sorted.count / 2] / 1e6) * 100).rounded() / 100])
        }

        // What macOS sent the camera: kind 1 command, 2 class request, 3 data dropped,
        // 4 SET_CONFIGURATION; then the code and its argument.
        r = await send(cam, command(opGetLog))
        let (log, _) = payload(r.data, code: opGetLog)
        var entries: [String] = []
        if log.count >= 4 {
            let n = le32(log, 0)
            for i in 0 ..< n where 4 + 8 * i + 8 <= log.count {
                let e = 4 + 8 * i
                entries.append(String(format: "%d %04x %08x", log[log.startIndex + e],
                                      le16(log, e + 1), le32(log, e + 3)))
            }
        }
        emit("log", ["entries": entries, "response": response(r.response)?.code ?? -1])

        cam.requestCloseSession(options: nil) { _ in
            emit("done", ["ok": !failed])
            exit(failed ? 1 : 0)
        }
    }

    func go(_ cam: ICCameraDevice) {
        guard !started else { return }
        started = true
        Task { await self.run(cam) }
    }

    // ICDeviceBrowserDelegate
    func deviceBrowser(_ browser: ICDeviceBrowser, didAdd device: ICDevice, moreComing: Bool) {
        emit("device", ["name": device.name ?? "", "usb": String(format: "%04x:%04x",
                        device.usbVendorID, device.usbProductID),
                        "camera": device is ICCameraDevice])
        guard camera == nil, let cam = device as? ICCameraDevice, device.usbVendorID == 0x1209 else { return }
        camera = cam
        cam.delegate = self
        cam.requestOpenSession(options: nil) { error in
            emit("open_session", ["error": error.map { "\($0)" } ?? NSNull()])
            if error != nil { exit(1) }
            // Some cameras never report a complete catalog; start anyway after 5 s.
            DispatchQueue.main.asyncAfter(deadline: .now() + 5) { self.go(cam) }
        }
    }

    func deviceBrowser(_ browser: ICDeviceBrowser, didRemove device: ICDevice, moreGoing: Bool) {
        emit("device_removed", ["name": device.name ?? ""])
    }

    // ICDeviceDelegate
    func didRemove(_ device: ICDevice) { emit("removed", [:]); exit(1) }
    func device(_ device: ICDevice, didOpenSessionWithError error: Error?) {}
    func device(_ device: ICDevice, didCloseSessionWithError error: Error?) {}
    func device(_ device: ICDevice, didEncounterError error: Error?) {
        emit("device_error", ["error": error.map { "\($0)" } ?? NSNull()])
    }

    // ICCameraDeviceDelegate
    func deviceDidBecomeReady(withCompleteContentCatalog device: ICCameraDevice) {
        emit("ready", ["items": device.mediaFiles?.count ?? 0])
        go(device)
    }
    func cameraDevice(_ camera: ICCameraDevice, didAdd items: [ICCameraItem]) {}
    func cameraDevice(_ camera: ICCameraDevice, didRemove items: [ICCameraItem]) {}
    func cameraDevice(_ camera: ICCameraDevice, didReceiveThumbnail thumbnail: CGImage?,
                      for item: ICCameraItem, error: Error?) {}
    func cameraDevice(_ camera: ICCameraDevice, didReceiveMetadata metadata: [AnyHashable: Any]?,
                      for item: ICCameraItem, error: Error?) {}
    func cameraDevice(_ camera: ICCameraDevice, didRenameItems items: [ICCameraItem]) {}
    func cameraDeviceDidChangeCapability(_ camera: ICCameraDevice) {}
    func cameraDevice(_ camera: ICCameraDevice, didReceivePTPEvent eventData: Data) {
        emit("ptp_event", ["bytes": eventData.count])
    }
    func cameraDeviceDidRemoveAccessRestriction(_ device: ICDevice) {}
    func cameraDeviceDidEnableAccessRestriction(_ device: ICDevice) {}
}

let runner = Runner()
runner.start()
RunLoop.main.run()
