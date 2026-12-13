import AppKit
import SwiftUI
import UniformTypeIdentifiers

@main
struct SessionConvertApp: App {
    @State private var model = ConversionModel()

    var body: some Scene {
        WindowGroup("SessionConvert") {
            ConverterView(model: model)
                .frame(minWidth: 660, minHeight: 520)
        }
        .defaultSize(width: 760, height: 720)
    }
}

private struct ConverterView: View {
    @Bindable var model: ConversionModel
    @State private var advanced = false

    private static let projectTypes = ["aaf", "omf"].compactMap { UTType(filenameExtension: $0) }

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    sources.disabled(model.busy)
                    if !model.analysis.isEmpty { analysis }
                    exportSettings.disabled(model.busy)
                    if !model.conversion.isEmpty { results }
                    if !model.diagnostics.isEmpty {
                        DisclosureGroup("Diagnostics") {
                            Text(verbatim: model.diagnostics)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(.top, 6)
                        }
                    }
                }
                .padding(24)
                .frame(maxWidth: 940)
                .frame(maxWidth: .infinity)
            }
            Divider()
            footer
                .padding(.horizontal, 24)
                .padding(.vertical, 14)
        }
    }

    private var sources: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Sources").font(.title3.weight(.semibold))
            HStack(alignment: .top, spacing: 12) {
                DropBox(title: "AAF / OMF Projects", prompt: "Drop AAF or OMF files here", actionTitle: "Add Projects…",
                        icon: "doc.on.doc", files: model.projects, select: chooseProjects,
                        remove: { file in model.projects.removeAll { $0 == file } }, drop: model.addProjects)
                DropBox(title: "Reference Video", prompt: "Drop a reference video here", actionTitle: "Choose Video…",
                        icon: "film", files: model.video.map { [$0] } ?? [], select: chooseVideo,
                        remove: { _ in model.video = nil }, drop: model.setVideo)
            }
            HStack {
                Text("Media Folders").font(.headline)
                Spacer()
                Button("Add Media Folder…", systemImage: "folder.badge.plus") {
                    model.addRoots(selectFiles(folders: true, multiple: true))
                }
            }
            ForEach(model.roots, id: \.self) { url in
                FileRow(url: url) { model.roots.removeAll { $0 == url } }
            }
        }
    }

    private var analysis: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Analysis").font(.title3.weight(.semibold))
            ForEach(Array(model.analysis.enumerated()), id: \.offset) { _, item in
                GroupBox {
                    VStack(alignment: .leading, spacing: 8) {
                        if let timeline = item.timeline {
                            HStack(alignment: .top) {
                                VStack(alignment: .leading, spacing: 3) {
                                    let filename = item.input.map { URL(fileURLWithPath: $0).lastPathComponent }
                                    Text(verbatim: filename ?? timeline.name).font(.headline)
                                    let format = [timeline.format, timeline.version].compactMap { $0 }.joined(separator: " ")
                                    Text(verbatim: timeline.name == filename ? format : "\(timeline.name) · \(format)")
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                                StatusText(status: item.status)
                            }
                            HStack(alignment: .top, spacing: 17) {
                                metric("Tracks", timeline.tracks.count.formatted())
                                metric("Media Files", timeline.sources.count.formatted())
                                metric("Duration", durationLabel(timeline.duration))
                                metric("Video Frame Rate", frameRateLabel(item.referenceVideo?.frameRate ?? timeline.frameRate))
                                metric("Start Timecode", timeline.timecodeLabel ?? String(localized: "Unavailable"))
                            }
                            mediaProblems(timeline.unresolved)
                            warnings(timeline.warnings)
                        } else {
                            HStack {
                                if let input = item.input { Text(verbatim: URL(fileURLWithPath: input).lastPathComponent) }
                                Spacer()
                                StatusText(status: item.status)
                            }
                        }
                        if let error = item.error ?? item.referenceVideoError {
                            Text(verbatim: error).foregroundStyle(.red).textSelection(.enabled)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
    }

    private var exportSettings: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Output").font(.title3.weight(.semibold))
            GroupBox {
                VStack(alignment: .leading, spacing: 12) {
                    HStack {
                        Label("Output Folder", systemImage: "folder")
                        if let folder = model.output {
                            Text(verbatim: folder.path).lineLimit(1).truncationMode(.middle)
                                .foregroundStyle(.secondary).help(folder.path)
                        }
                        Spacer()
                        Button("Choose Folder…") {
                            if let folder = selectFiles(folders: true, createFolders: true).first {
                                model.output = folder
                            }
                        }
                    }
                    HStack(spacing: 20) {
                        Toggle("Video + WAV Stems", isOn: $model.stems)
                        Toggle("Ableton Live Project", isOn: $model.ableton)
                    }
                    Divider()
                    Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 9) {
                        GridRow {
                            Text("Time Origin")
                            Picker("Time Origin", selection: $model.origin) {
                                ForEach(Origin.allCases, id: \.self) { origin in
                                    Text(verbatim: origin.title).tag(origin)
                                        .disabled(origin == .video && model.audioOnly)
                                }
                            }
                            .labelsHidden()
                            if model.origin == .custom {
                                TextField("Custom Timecode", text: $model.originTimecode, prompt: Text(verbatim: "01:00:00:00"))
                                    .labelsHidden().frame(maxWidth: 145)
                            }
                        }
                        if model.video != nil && !model.audioOnly {
                            GridRow {
                                Text("Video Sync")
                                Picker("Video Sync", selection: $model.sync) {
                                    ForEach(VideoSync.allCases, id: \.self) { sync in
                                        Text(verbatim: sync.title).tag(sync)
                                    }
                                }
                                .labelsHidden()
                                switch model.sync {
                                case .embedded: EmptyView()
                                case .offset:
                                    TextField("Frame Offset", text: $model.frameOffset)
                                        .labelsHidden().frame(maxWidth: 95)
                                case .timecode:
                                    TextField("Reference Timecode", text: $model.videoTimecode, prompt: Text(verbatim: "01:00:00:00"))
                                        .labelsHidden().frame(maxWidth: 145)
                                }
                            }
                        }
                        if !model.audioOnly {
                            GridRow {
                                Text("Video Format")
                                Picker("Video Format", selection: $model.format) {
                                    ForEach(VideoFormat.allCases, id: \.self) { option in
                                        Text(verbatim: option.title).tag(option)
                                    }
                                }
                                .labelsHidden()
                            }
                        }
                        if model.stems {
                            GridRow {
                                Text("WAV Stem Channels")
                                Picker("WAV Stem Channels", selection: $model.stemsChannels) {
                                    ForEach(StereoChannels.allCases, id: \.self) { option in
                                        Text(verbatim: option.title).tag(option)
                                    }
                                }
                                .labelsHidden()
                            }
                            GridRow {
                                Text("Sample Rate")
                                Picker("Sample Rate", selection: $model.sampleRate) {
                                    Text("Source Rate").tag("source")
                                    ForEach(["44100", "48000", "88200", "96000", "192000"], id: \.self) { rate in
                                        Text(verbatim: "\(rate) Hz").tag(rate)
                                    }
                                }
                                .labelsHidden()
                            }
                            GridRow {
                                Text("Bit Depth")
                                Picker("Bit Depth", selection: $model.bitDepth) {
                                    Text(verbatim: "16-bit").tag("16")
                                    Text(verbatim: "24-bit").tag("24")
                                    Text(verbatim: "32-bit float").tag("float32")
                                }
                                .labelsHidden()
                            }
                        }
                        if model.ableton {
                            GridRow {
                                Text("Live Project Channels")
                                Picker("Live Project Channels", selection: $model.abletonChannels) {
                                    ForEach(StereoChannels.allCases, id: \.self) { option in
                                        Text(verbatim: option.title).tag(option)
                                    }
                                }
                                .labelsHidden()
                            }
                            GridRow {
                                Text("Ableton Tempo (BPM)")
                                TextField("Ableton Tempo (BPM)", text: $model.tempo)
                                    .labelsHidden().frame(maxWidth: 95)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)

                    DisclosureGroup("Advanced", isExpanded: $advanced) {
                        VStack(alignment: .leading, spacing: 10) {
                            Toggle("Audio Only", isOn: $model.audioOnly)
                                .onChange(of: model.audioOnly) { _, value in
                                    if value && model.origin == .video { model.origin = .project }
                                }
                            Toggle("Keep Reference Audio", isOn: $model.referenceAudio)
                                .disabled(model.audioOnly)
                            if model.stems {
                                Picker("Fader Mode", selection: $model.postFader) {
                                    Text("Pre-Fader").tag(false)
                                    Text("Post-Fader").tag(true)
                                }
                                .frame(maxWidth: 260)
                            }
                            if model.ableton {
                                attachment("Live Template", "Choose Template…", file: model.alsTemplate,
                                           choose: { model.alsTemplate = selectFiles(types: Self.types("als")).first ?? model.alsTemplate },
                                           remove: { model.alsTemplate = nil })
                            }
                            attachment("Relink Map", "Choose Relink Map…", file: model.relinkMap,
                                       choose: { model.relinkMap = selectFiles(types: [.json]).first ?? model.relinkMap },
                                       remove: { model.relinkMap = nil })
                        }
                        .padding(.top, 9)
                    }
                }
                .padding(4)
            }
        }
    }

    private var results: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Conversion Results").font(.title3.weight(.semibold))
            ForEach(Array(model.conversion.enumerated()), id: \.offset) { _, item in
                GroupBox {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            if let input = item.input {
                                Text(verbatim: URL(fileURLWithPath: input).lastPathComponent).font(.headline)
                            }
                            Spacer()
                            StatusText(status: item.status)
                        }
                        if let error = item.error {
                            Text(verbatim: error).foregroundStyle(.red).textSelection(.enabled)
                        }
                        mediaProblems(item.unresolved ?? [])
                        warnings(item.warnings ?? [])
                        if let exports = item.exports {
                            if let stem = exports["stems"] { exportRow("Video + WAV Stems", result: stem) }
                            if let als = exports["als"] { exportRow("Ableton Live Project", result: als) }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
    }

    private var footer: some View {
        VStack(alignment: .leading, spacing: 9) {
            if model.busy {
                HStack(spacing: 8) {
                    Text(verbatim: model.progressTitle).font(.callout.weight(.medium))
                    if let progress = model.progress {
                        Text(verbatim: URL(fileURLWithPath: progress.input).lastPathComponent)
                            .foregroundStyle(.secondary).lineLimit(1)
                    }
                    Spacer()
                    if let progress = model.progress, progress.total > 0 {
                        Text(verbatim: "\(progress.done) / \(progress.total)").monospacedDigit()
                    }
                }
                if let progress = model.progress, progress.total > 0 {
                    ProgressView(value: Double(progress.done), total: Double(progress.total))
                        .accessibilityLabel(model.progressTitle)
                } else {
                    ProgressView().progressViewStyle(.linear).accessibilityLabel(model.progressTitle)
                }
            }
            HStack {
                Text(verbatim: model.message ?? model.setupIssue ?? String(localized: "Ready"))
                    .font(.callout).foregroundStyle(.secondary)
                    .lineLimit(2)
                Spacer()
                if let output = model.output {
                    Button("Open Output Folder", systemImage: "folder") { NSWorkspace.shared.open(output) }
                        .disabled(model.busy)
                }
                Button("Analyze", action: model.analyze).disabled(model.busy || model.projects.isEmpty)
                if model.busy {
                    Button("Cancel", action: model.cancel).disabled(model.cancelling)
                } else {
                    Button("Convert", action: model.convert)
                        .buttonStyle(.borderedProminent)
                        .keyboardShortcut(.defaultAction)
                        .disabled(model.setupIssue != nil)
                }
            }
        }
    }

    private func exportRow(_ title: LocalizedStringKey, result: ExportSummary) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 8) {
                Text(title).font(.headline)
                StatusText(status: result.status)
                Spacer()
                if let path = result.directory {
                    let folder = URL(fileURLWithPath: path, isDirectory: true)
                    Button("Open Folder") { NSWorkspace.shared.open(folder) }
                    Button("Open Report") { NSWorkspace.shared.open(folder.appending(path: "Conversion_Report.json")) }
                    Button("Verify") { model.verify(path) }.disabled(model.busy)
                }
            }
            if let path = result.directory, let verification = model.verification[path] {
                HStack {
                    Text("Verification")
                    StatusText(status: verification.status)
                    if let error = verification.error { Text(verbatim: error).textSelection(.enabled) }
                }
                .font(.callout)
            }
            if let error = result.error { Text(verbatim: error).foregroundStyle(.red).textSelection(.enabled) }
            warnings(result.warnings ?? [])
        }
    }

    @ViewBuilder private func warnings(_ warnings: [String]) -> some View {
        ForEach(Array(warnings.enumerated()), id: \.offset) { _, warning in
            Label { Text(verbatim: warning).textSelection(.enabled) } icon: {
                Image(systemName: "exclamationmark.triangle")
            }
            .font(.callout)
            .foregroundStyle(.secondary)
        }
    }

    @ViewBuilder private func mediaProblems(_ issues: [MediaIssue]) -> some View {
        if !issues.isEmpty {
            DisclosureGroup("Media Issues") {
                ForEach(Array(issues.enumerated()), id: \.offset) { _, issue in
                    VStack(alignment: .leading, spacing: 3) {
                        Text(verbatim: issue.locator).textSelection(.enabled)
                        Text(verbatim: issue.error ?? issue.status).foregroundStyle(.secondary)
                        if let count = issue.shotCount, let position = issue.firstPosition {
                            Text("Affected shots: \(count) · First position: \(position) s")
                                .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                        }
                        ForEach(issue.candidates ?? [], id: \.self) { path in
                            Text(verbatim: path).font(.caption).textSelection(.enabled)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, 3)
                }
            }
            .foregroundStyle(.orange)
        }
    }

    private func metric(_ label: LocalizedStringKey, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).foregroundStyle(.secondary)
            Text(verbatim: value).monospacedDigit()
        }
        .font(.callout)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func attachment(_ title: LocalizedStringKey, _ action: LocalizedStringKey, file: URL?,
                            choose: @escaping () -> Void, remove: @escaping () -> Void) -> some View {
        HStack(spacing: 8) {
            Text(title)
            if let file { FileRow(url: file, remove: remove) }
            Spacer()
            Button(action, action: choose)
        }
    }

    private func chooseProjects() { model.addProjects(selectFiles(types: Self.projectTypes, multiple: true)) }
    private func chooseVideo() { _ = model.setVideo(selectFiles(types: [.movie])) }

    private static func types(_ ext: String) -> [UTType] { UTType(filenameExtension: ext).map { [$0] } ?? [] }

    private func selectFiles(types: [UTType] = [], folders: Bool = false, multiple: Bool = false,
                             createFolders: Bool = false) -> [URL] {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = folders
        panel.canChooseFiles = !folders
        panel.canCreateDirectories = createFolders
        panel.allowsMultipleSelection = multiple
        panel.allowedContentTypes = types
        return panel.runModal() == .OK ? panel.urls : []
    }

    private func durationLabel(_ value: String) -> String {
        guard let seconds = rational(value), seconds.isFinite, seconds >= 0 else { return value }
        return seconds.formatted(.number.precision(.fractionLength(0...3))) + " s"
    }

    private func frameRateLabel(_ value: String?) -> String {
        guard let value else { return String(localized: "Unavailable") }
        guard let fps = rational(value) else { return value }
        return fps.formatted(.number.precision(.fractionLength(0...3))) + " fps"
    }

    private func rational(_ value: String) -> Double? {
        let parts = value.split(separator: "/")
        guard let numerator = parts.first.flatMap({ Double($0) }) else { return nil }
        if parts.count == 1 { return numerator }
        guard parts.count == 2, let denominator = Double(parts[1]), denominator != 0 else { return nil }
        return numerator / denominator
    }
}

private struct StatusText: View {
    let status: String

    var body: some View {
        Text(verbatim: displayStatus(status))
            .font(.callout.weight(.medium))
            .foregroundStyle(status == "Failed" ? Color.red : status == "Partial Success" ? .orange : .secondary)
    }
}

private struct FileRow: View {
    let url: URL
    let remove: () -> Void

    var body: some View {
        HStack(spacing: 6) {
            Text(verbatim: url.lastPathComponent)
                .lineLimit(1).truncationMode(.middle).help(url.path)
            Button("Remove", systemImage: "xmark.circle.fill", action: remove)
                .labelStyle(.iconOnly).buttonStyle(.plain).foregroundStyle(.secondary)
        }
        .font(.callout)
    }
}

private struct DropBox: View {
    let title: LocalizedStringKey
    let prompt: LocalizedStringKey
    let actionTitle: LocalizedStringKey
    let icon: String
    let files: [URL]
    let select: () -> Void
    let remove: (URL) -> Void
    let drop: ([URL]) -> Bool
    @State private var targeted = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(title, systemImage: icon).font(.headline)
            if files.isEmpty {
                Text(prompt).font(.callout).foregroundStyle(.secondary)
            } else {
                ForEach(files, id: \.self) { file in FileRow(url: file) { remove(file) } }
            }
            Button(actionTitle, action: select).padding(.top, 3)
        }
        .padding(12)
        .frame(maxWidth: .infinity, minHeight: 95, alignment: .topLeading)
        .background(targeted ? Color.accentColor.opacity(0.11) : Color.secondary.opacity(0.04),
                    in: RoundedRectangle(cornerRadius: 8))
        .overlay {
            RoundedRectangle(cornerRadius: 8)
                .strokeBorder(targeted ? Color.accentColor : Color.secondary.opacity(0.40),
                              style: StrokeStyle(lineWidth: 1, dash: [4, 3]))
                .allowsHitTesting(false)
        }
        .dropDestination(for: URL.self) { items, _ in drop(items) } isTargeted: { targeted = $0 }
    }
}
