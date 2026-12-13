import Foundation
import Observation

struct MediaIssue: Decodable {
    let locator: String
    let status: String
    let kind: String
    let candidates: [String]?
    let error: String?
    let shotCount: Int?
    let firstPosition: String?
}

struct TimelineSummary: Decodable {
    struct Track: Decodable { let name: String }
    struct Source: Decodable { let name: String }

    let name: String
    let format: String
    let version: String?
    let duration: String
    let frameRate: String?
    let timecodeLabel: String?
    let tracks: [Track]
    let sources: [String: Source]
    let warnings: [String]
    let unresolved: [MediaIssue]
}

struct ReferenceSummary: Decodable {
    let frameRate: String
    let timecode: String?
}

struct ExportSummary: Decodable {
    let status: String
    let directory: String?
    let error: String?
    let warnings: [String]?
}

struct ProjectResult: Decodable {
    let input: String?
    let status: String
    let error: String?
    let timeline: TimelineSummary?
    let referenceVideo: ReferenceSummary?
    let referenceVideoError: String?
    let unresolved: [MediaIssue]?
    let warnings: [String]?
    let exports: [String: ExportSummary]?
}

private struct CancelledJob: Decodable {
    let status: String
    let results: [ProjectResult]?
}

enum Origin: String, CaseIterable {
    case project, video, earliest, custom

    var title: String.LocalizationValue {
        switch self {
        case .project: "Project Start"
        case .video: "Video Start"
        case .earliest: "Earliest Media"
        case .custom: "Custom Timecode"
        }
    }
}

enum VideoSync: String, CaseIterable {
    case embedded, offset, timecode

    var title: String.LocalizationValue {
        switch self {
        case .embedded: "Embedded Timecode"
        case .offset: "Frame Offset"
        case .timecode: "Reference Timecode"
        }
    }
}

enum VideoFormat: String, CaseIterable {
    case auto, mov = "mov-h264", proxy = "mov-prores-proxy", mp4 = "mp4-h264"

    var title: String.LocalizationValue {
        switch self {
        case .auto: "Automatic"
        case .mov: "MOV · H.264"
        case .proxy: "MOV · ProRes Proxy"
        case .mp4: "MP4 · H.264"
        }
    }
}

enum StereoChannels: String, CaseIterable {
    case preserve, split = "split-lr"

    var title: String.LocalizationValue {
        switch self {
        case .preserve: "Preserve Original Channels"
        case .split: "Split Stereo to Mono (L/R)"
        }
    }
}

func displayStatus(_ status: String, language: InterfaceLanguage) -> String {
    switch status {
    case "Success", "pass": language.text("Success")
    case "Partial Success": language.text("Partial Success")
    case "Failed": language.text("Failed")
    case "Cancelled": language.text("Cancelled")
    default: status
    }
}

@MainActor @Observable final class ConversionModel {
    enum Operation: String { case inspect, convert, verify }

    private let engine: EngineRunner
    private var task: Task<Void, Never>?
    private var runID: UUID?

    var projects: [URL] = [] { didSet { analysis = [] } }
    var video: URL? { didSet { analysis = [] } }
    var roots: [URL] = [] { didSet { analysis = [] } }
    var relinkMap: URL? { didSet { analysis = [] } }
    var output: URL?
    var alsTemplate: URL?

    var stems = true
    var ableton = true
    var audioOnly = false
    var referenceAudio = false
    var postFader = false
    var origin = Origin.project
    var sync = VideoSync.embedded
    var format = VideoFormat.auto
    var frameOffset = "0"
    var videoTimecode = ""
    var originTimecode = ""
    var sampleRate = "48000"
    var bitDepth = "24"
    var stemsChannels = StereoChannels.preserve
    var abletonChannels = StereoChannels.preserve
    var tempo = "120"

    private(set) var analysis: [ProjectResult] = []
    private(set) var conversion: [ProjectResult] = []
    private(set) var verification: [String: ProjectResult] = [:]
    private(set) var operation: Operation?
    private(set) var progress: EngineProgress?
    private(set) var diagnostics = ""
    private(set) var message: String.LocalizationValue?
    private(set) var cancelling = false

    init(engine: EngineRunner = .bundled()) {
        self.engine = engine
    }

    var busy: Bool { operation != nil }

    var setupIssue: String.LocalizationValue? {
        if projects.isEmpty { return "Add an AAF or OMF project." }
        if video != nil && projects.count > 1 && !audioOnly {
            return "One reference video requires a single project."
        }
        if !stems && !ableton { return "Choose at least one export mode." }
        if output == nil { return "Choose an output folder." }
        return nil
    }

    var progressTitle: String.LocalizationValue {
        if cancelling { return "Cancelling…" }
        switch progress?.phase {
        case "stems": return "Rendering WAV Stems"
        case "picture": return "Aligning Reference Video"
        case "ableton": return "Building Ableton Project"
        case "verify": return "Verifying Output"
        case "finished": return "Finished"
        default: return operation == .verify ? "Verifying Output" : "Reading Project"
        }
    }

    @discardableResult func addProjects(_ locations: [URL]) -> Bool {
        let files = locations.filter { $0.isFileURL && ["aaf", "omf"].contains($0.pathExtension.lowercased()) }
        for file in files.map(\.standardizedFileURL) where !projects.contains(file) {
            projects.append(file)
        }
        return !files.isEmpty
    }

    func setVideo(_ locations: [URL]) -> Bool {
        guard locations.count == 1, let file = locations.first, file.isFileURL,
              let type = try? file.resourceValues(forKeys: [.isRegularFileKey]), type.isRegularFile == true,
              !["aaf", "omf"].contains(file.pathExtension.lowercased()) else { return false }
        video = file.standardizedFileURL
        audioOnly = false
        return true
    }

    @discardableResult func addRoots(_ locations: [URL]) -> Bool {
        var accepted = false
        for location in locations where location.isFileURL {
            let folder = URL(fileURLWithPath: location.standardizedFileURL.path, isDirectory: true)
            var isDirectory: ObjCBool = false
            guard FileManager.default.fileExists(atPath: folder.path, isDirectory: &isDirectory),
                  isDirectory.boolValue else { continue }
            accepted = true
            if !roots.contains(folder) { roots.append(folder) }
        }
        return accepted
    }

    func analyze() {
        guard !projects.isEmpty else { return }
        analysis = []
        let picture = projects.count == 1 ? video.map { ["--video", $0.path] } ?? [] : []
        start(.inspect, arguments: commonArguments + picture, inputs: projects)
    }

    func convert() {
        guard setupIssue == nil, let output else { return }
        conversion = []
        verification = [:]
        let modes = [stems ? "stems" : nil, ableton ? "als" : nil].compactMap { $0 }
        var arguments = commonArguments + ["--output", output.path, "--export", modes.joined(separator: ",")]
        if audioOnly { arguments.append("--audio-only") }
        if stems {
            arguments += ["--sample-rate", sampleRate, "--bit-depth", bitDepth,
                          "--stems-mode", postFader ? "post-fader" : "pre-fader",
                          "--stems-channels", stemsChannels.rawValue]
        }
        if ableton {
            arguments += ["--tempo", tempo.trimmingCharacters(in: .whitespacesAndNewlines),
                          "--als-channels", abletonChannels.rawValue]
            if let alsTemplate { arguments += ["--als-template", alsTemplate.path] }
        }
        if !audioOnly {
            arguments += ["--video-format", format.rawValue]
            if referenceAudio { arguments.append("--keep-video-audio") }
            if let video {
                arguments += ["--video", video.path]
                switch sync {
                case .embedded: break
                case .offset: arguments += ["--video-offset", frameOffset.trimmingCharacters(in: .whitespacesAndNewlines)]
                case .timecode: arguments += ["--video-timecode", videoTimecode.trimmingCharacters(in: .whitespacesAndNewlines)]
                }
            }
        }
        switch origin {
        case .custom: arguments += ["--origin-timecode", originTimecode.trimmingCharacters(in: .whitespacesAndNewlines)]
        case .video where audioOnly: arguments += ["--origin", Origin.project.rawValue]
        default: arguments += ["--origin", origin.rawValue]
        }
        start(.convert, arguments: arguments, inputs: projects)
    }

    func verify(_ path: String) {
        start(.verify, arguments: [], inputs: [URL(fileURLWithPath: path)])
    }

    func cancel() {
        guard let task, !cancelling else { return }
        cancelling = true
        task.cancel()
    }

    private var commonArguments: [String] {
        var arguments = roots.flatMap { ["--media-root", $0.path] }
        if let relinkMap { arguments += ["--relink-map", relinkMap.path] }
        return arguments
    }

    private func start(_ kind: Operation, arguments: [String], inputs: [URL]) {
        guard !busy else { return }
        let id = UUID()
        let argv = [kind.rawValue, "--progress-json"] + arguments + ["--"] + inputs.map(\.path)
        runID = id
        operation = kind
        progress = nil
        message = nil
        diagnostics = ""
        task = Task { [weak self, engine] in
            guard let self else { return }
            defer {
                self.task = nil
                self.runID = nil
                self.operation = nil
                self.progress = nil
                self.cancelling = false
            }
            do {
                let result = try await engine.run(arguments: argv) { [weak self] event in
                    Task { @MainActor in
                        guard let self, self.runID == id else { return }
                        self.progress = event
                    }
                }
                self.diagnostics = result.stderr
                let decoder = JSONDecoder()
                decoder.keyDecodingStrategy = .convertFromSnakeCase
                let cancelled = result.statusCode == 130 || Task.isCancelled
                if let job = try? decoder.decode(CancelledJob.self, from: result.stdout), job.status == "Cancelled" {
                    if kind == .convert { self.conversion = job.results ?? [] }
                    self.message = "Cancelled"
                    return
                }
                let decoded: [ProjectResult]
                do {
                    if let single = try? decoder.decode(ProjectResult.self, from: result.stdout) {
                        decoded = [single]
                    } else {
                        decoded = try decoder.decode([ProjectResult].self, from: result.stdout)
                    }
                } catch {
                    if cancelled {
                        self.message = "Cancelled"
                        return
                    }
                    let raw = String(decoding: result.stdout.prefix(4000), as: UTF8.self)
                    self.diagnostics = [self.diagnostics, raw].filter { !$0.isEmpty }.joined(separator: "\n")
                    self.message = "The conversion engine returned an unreadable response."
                    return
                }
                switch kind {
                case .inspect: self.analysis = decoded
                case .convert: self.conversion = decoded
                case .verify: self.verification[inputs[0].path] = decoded.first
                }
                self.message = cancelled || decoded.contains(where: { $0.status == "Cancelled" })
                    ? "Cancelled" : "Finished"
            } catch is CancellationError {
                self.message = "Cancelled"
            } catch {
                self.message = "Failed"
                self.diagnostics = error.localizedDescription
            }
        }
    }
}
