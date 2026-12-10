// macOS only. Asks AVFoundation (the engine behind QuickTime Player, Photos,
// Finder/Quick Look and iOS) whether it can play a file. Read-only.
// Usage: swift apple_playable.swift FILE      -> prints one JSON line
import AVFoundation
import Foundation

func fourcc(_ v: FourCharCode) -> String {
    let b = [24, 16, 8, 0].map { UInt8((v >> UInt32($0)) & 0xff) }
    return String(bytes: b, encoding: .ascii) ?? String(format: "%08x", v)
}

let args = CommandLine.arguments
guard args.count == 2 else { print("{\"error\":\"usage: swift apple_playable.swift FILE\"}"); exit(2) }
let asset = AVURLAsset(url: URL(fileURLWithPath: args[1]))
let done = DispatchSemaphore(value: 0)
var out: [String: Any] = [:]
Task {
    do {
        out["isPlayable"] = try await asset.load(.isPlayable)
        var tracks: [[String: Any]] = []
        for t in try await asset.load(.tracks) {
            let fds = try await t.load(.formatDescriptions)
            tracks.append([
                "type": t.mediaType.rawValue,
                "playable": try await t.load(.isPlayable),
                "fourcc": fds.map { fourcc(CMFormatDescriptionGetMediaSubType($0)) }.joined(separator: ","),
            ])
        }
        out["tracks"] = tracks
    } catch {
        out["isPlayable"] = false
        out["error"] = "\(error.localizedDescription)"
    }
    done.signal()
}
done.wait()
let data = try! JSONSerialization.data(withJSONObject: out, options: [.sortedKeys])
print(String(data: data, encoding: .utf8)!)
