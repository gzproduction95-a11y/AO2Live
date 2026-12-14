import AppKit
import SwiftUI
import UniformTypeIdentifiers

private let appName = "AO2Live"

@main
struct SessionConvertApp: App {
    @State private var model = ConversionModel()
    @AppStorage("interfaceLanguage") private var language = InterfaceLanguage.english

    var body: some Scene {
        WindowGroup(appName) {
            ConverterView(model: model, language: $language)
                .frame(minWidth: 660, minHeight: 480)
                .environment(\.locale, language.locale)
                .preferredColorScheme(.light)
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 806, height: 488)
        .commands {
            CommandMenu(language.text("Language")) {
                Picker(language.text("Language"), selection: $language) {
                    ForEach(InterfaceLanguage.allCases, id: \.self) { option in
                        Text(verbatim: option.name).tag(option)
                    }
                }
                .pickerStyle(.inline)
            }
        }
    }
}

private struct ConverterView: View {
    @Bindable var model: ConversionModel
    @Binding var language: InterfaceLanguage
    @State private var advanced = false

    private static let projectTypes = ConversionModel.projectExtensions.compactMap { UTType(filenameExtension: $0) }
    private static let rates: [(String, String.LocalizationValue)] = [
        ("source", "Source Rate"), ("44100", "44.1 kHz"), ("48000", "48 kHz"),
        ("88200", "88.2 kHz"), ("96000", "96 kHz"), ("192000", "192 kHz")
    ]
    private static let bitDepths: [(String, String.LocalizationValue)] = [
        ("16", "16-bit"), ("24", "24-bit"), ("float32", "32-bit float")
    ]

    var body: some View {
        VStack(spacing: 0) {
            Text(verbatim: appName)
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(ConsoleTheme.title)
                .frame(maxWidth: .infinity)
                .frame(height: 34)
                .background(ConsoleTheme.titleBar)
                .contentShape(Rectangle())
                .gesture(WindowDragGesture())
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    columns { sources } right: { syncSettings }
                        .disabled(model.busy)
                    if !model.analysis.isEmpty { analysis }
                    rule
                    columns { stemsSettings } right: { liveSettings }
                        .disabled(model.busy)
                    if !model.conversion.isEmpty { results }
                    if !model.diagnostics.isEmpty {
                        DisclosureGroup("Diagnostics") {
                            Text(verbatim: model.diagnostics)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(.top, 5)
                        }
                    }
                }
                .padding(.horizontal, 17)
                .padding(.vertical, 12)
            }
            rule
            footer
                .padding(.horizontal, 17)
                .padding(.vertical, 11)
        }
        .ignoresSafeArea(edges: .top)
        .background(ConsoleTheme.panel)
        .foregroundStyle(ConsoleTheme.ink)
        .font(.system(size: 13))
        .tint(ConsoleTheme.cyan)
        .buttonStyle(ConsoleButtonStyle())
        .toggleStyle(ConsoleToggleStyle())
    }

    private var rule: some View { ConsoleTheme.rule.frame(height: 1) }

    private func columns<L: View, R: View>(@ViewBuilder left: () -> L,
                                           @ViewBuilder right: () -> R) -> some View {
        HStack(alignment: .top, spacing: 16) {
            left().frame(maxWidth: .infinity, alignment: .topLeading)
            ConsoleTheme.rule.frame(width: 1)
            right().frame(maxWidth: .infinity, alignment: .topLeading)
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private func heading<H: View>(@ViewBuilder _ content: () -> H) -> some View {
        HStack(spacing: 9) {
            content().font(.system(size: 14, weight: .semibold))
            rule
        }
        .frame(minHeight: 23)
        .accessibilityAddTraits(.isHeader)
    }

    private func row<C: View>(_ title: LocalizedStringKey, width: CGFloat = 101,
                              @ViewBuilder control: () -> C) -> some View {
        HStack(spacing: 8) {
            Text(title).frame(width: width, alignment: .leading)
            control().frame(maxWidth: .infinity, alignment: .leading)
        }
        .frame(minHeight: 24)
    }

    private func picker<Value: Hashable>(
        _ title: LocalizedStringKey, selection: Binding<Value>, choices: [Value],
        label: @escaping (Value) -> String.LocalizationValue,
        isAvailable: @escaping (Value) -> Bool = { _ in true }
    ) -> some View {
        ConsolePicker(title: title, selection: selection, choices: choices,
                      label: { language.text(label($0)) }, isAvailable: isAvailable)
    }

    private var sources: some View {
        VStack(alignment: .leading, spacing: 6) {
            heading { Text("Sources") }
            row("Project") {
                ConsoleFileControl(files: model.projects, action: "Add Projects…",
                                   emptyTitle: language.text("Add Projects…"),
                                   select: chooseProjects, remove: { file in model.projects.removeAll { $0 == file } },
                                   drop: model.addProjects)
            }
            ForEach(model.projects, id: \.self) { project in
                if let choices = model.fcpxChoices[project.path], !choices.isEmpty {
                    timelinePicker(project, choices: choices)
                }
            }
            row("Reference") {
                ConsoleFileControl(files: model.video.map { [$0] } ?? [], action: "Choose Video…",
                                   emptyTitle: language.text("Choose Video…"),
                                   select: chooseVideo, remove: { _ in model.video = nil }, drop: model.setVideo)
            }
            row("Media Folder") {
                ConsoleFileControl(files: model.roots, action: "Add Media Folder…",
                                   emptyTitle: language.text("Add Media Folder…"),
                                   select: { model.addRoots(selectFiles(folders: true, multiple: true)) },
                                   remove: { file in model.roots.removeAll { $0 == file } },
                                   drop: model.addRoots)
            }
            Button("Analyze", action: model.analyze)
                .padding(.leading, 109)
                .disabled(model.projects.isEmpty)
        }
    }

    private func timelinePicker(_ project: URL, choices: [FCPXMLProject]) -> some View {
        row("Timeline") {
            let selected = model.fcpxSelection[project.path]
            let current = choices.first { $0.id == selected }
            ConsoleMenu(value: current.map { timelineLabel($0, choices: choices) } ??
                        language.text("Choose a Timeline")) {
                ForEach(choices) { choice in
                    Toggle(isOn: Binding(
                        get: { selected == choice.id },
                        set: { _ in model.selectTimeline(choice.id, for: project) }
                    )) {
                        Text(verbatim: timelineLabel(choice, choices: choices))
                    }
                }
            }
            .accessibilityLabel(Text("Timeline"))
            .accessibilityHint(project.lastPathComponent)
        }
    }

    private func timelineLabel(_ project: FCPXMLProject, choices: [FCPXMLProject]) -> String {
        var pieces = [project.event, project.name, project.duration.map(durationLabel)].compactMap { $0 }
        if choices.filter({ $0.name == project.name && $0.event == project.event &&
            $0.duration == project.duration }).count > 1,
           let index = choices.firstIndex(where: { $0.id == project.id }) {
            pieces.append("#\(index + 1)")
        }
        return pieces.joined(separator: " · ")
    }

    private var syncSettings: some View {
        VStack(alignment: .leading, spacing: 6) {
            heading { Text("Sync") }
            if model.video != nil && !model.audioOnly {
                row("Sync Mode", width: 85) {
                    picker("Video Sync", selection: $model.sync, choices: VideoSync.allCases, label: { $0.title })
                }
                switch model.sync {
                case .embedded:
                    EmptyView()
                case .offset:
                    row("Offset", width: 85) {
                        ConsoleField(title: "Frame Offset", text: $model.frameOffset, unit: "Frames")
                    }
                case .timecode:
                    row("Timecode", width: 85) {
                        ConsoleField(title: "Reference Timecode", text: $model.videoTimecode)
                    }
                }
            } else {
                row("Time Origin", width: 85) { originPicker }
                if model.origin == .custom {
                    row("Timecode", width: 85) {
                        ConsoleField(title: "Custom Timecode", text: $model.originTimecode)
                    }
                }
            }
            if model.analysis.count == 1, let result = model.analysis.first, let timeline = result.timeline {
                HStack(spacing: 16) {
                    Text(verbatim: timeline.timecodeLabel ?? language.text("Unavailable"))
                        .accessibilityLabel(Text("Start Timecode"))
                    Text(verbatim: frameRateLabel(result.referenceVideo?.frameRate ?? timeline.frameRate))
                        .accessibilityLabel(Text("Video Frame Rate"))
                }
                .monospacedDigit()
                .textSelection(.enabled)
                .frame(minHeight: 24, alignment: .leading)
            }
        }
    }

    private var originPicker: some View {
        picker("Time Origin", selection: $model.origin, choices: Origin.allCases, label: { $0.title },
               isAvailable: { $0 != .video || !model.audioOnly })
    }

    private var stemsSettings: some View {
        VStack(alignment: .leading, spacing: 6) {
            heading {
                Toggle("WAV Stems", isOn: $model.stems)
                    .help("Video + WAV Stems")
            }
            VStack(alignment: .leading, spacing: 6) {
                row("Sample Rate") {
                    picker("Sample Rate", selection: $model.sampleRate, choices: Self.rates.map(\.0), label: { rate in
                        Self.rates.first { $0.0 == rate }?.1 ?? "Source Rate"
                    })
                }
                row("Bit Depth") {
                    picker("Bit Depth", selection: $model.bitDepth, choices: Self.bitDepths.map(\.0), label: { depth in
                        Self.bitDepths.first { $0.0 == depth }?.1 ?? "24-bit"
                    })
                }
                row("Channels") { channelPicker("WAV Stem Channels", selection: $model.stemsChannels) }
            }
            .disabled(!model.stems)
        }
    }

    private var liveSettings: some View {
        VStack(alignment: .leading, spacing: 6) {
            heading { Toggle("Live Project", isOn: $model.ableton) }
            VStack(alignment: .leading, spacing: 6) {
                row("Tempo") { ConsoleField(title: "Ableton Tempo (BPM)", text: $model.tempo, unit: "BPM") }
                Spacer(minLength: 0).frame(height: 24)
                row("Channels") { channelPicker("Live Project Channels", selection: $model.abletonChannels) }
            }
            .disabled(!model.ableton)
        }
    }

    private func channelPicker(_ title: LocalizedStringKey, selection: Binding<StereoChannels>) -> some View {
        picker(title, selection: selection, choices: StereoChannels.allCases, label: { $0.title })
    }

    private var advancedSettings: some View {
        VStack(alignment: .leading, spacing: 8) {
            heading { Text("Advanced") }
            Toggle("Audio Only", isOn: $model.audioOnly)
                .onChange(of: model.audioOnly) { _, value in
                    if value && model.origin == .video { model.origin = .project }
                }
            Toggle("Keep Reference Audio", isOn: $model.referenceAudio).disabled(model.audioOnly)
            if model.video != nil && !model.audioOnly {
                row("Time Origin") { originPicker }
                if model.origin == .custom {
                    row("Timecode") { ConsoleField(title: "Custom Timecode", text: $model.originTimecode) }
                }
            }
            if !model.audioOnly {
                row("Video Format") {
                    picker("Video Format", selection: $model.format, choices: VideoFormat.allCases, label: { $0.title })
                }
            }
            if model.stems {
                row("Fader Mode") {
                    picker("Fader Mode", selection: $model.postFader, choices: [false, true],
                           label: { $0 ? "Post-Fader" : "Pre-Fader" })
                }
            }
            if model.ableton {
                row("Live Template") {
                    ConsoleFileControl(files: model.alsTemplate.map { [$0] } ?? [], action: "Choose Template…",
                                       emptyTitle: language.text("Choose Template…"),
                                       select: {
                                           if let file = selectFiles(types: Self.types("als")).first {
                                               model.alsTemplate = file
                                           }
                                       }, remove: { _ in model.alsTemplate = nil })
                }
            }
            row("Relink Map") {
                ConsoleFileControl(files: model.relinkMap.map { [$0] } ?? [], action: "Choose Relink Map…",
                                   emptyTitle: language.text("Choose Relink Map…"),
                                   select: {
                                       if let file = selectFiles(types: [.json]).first { model.relinkMap = file }
                                   }, remove: { _ in model.relinkMap = nil })
            }
        }
        .padding(13)
        .frame(width: 410)
        .background(ConsoleTheme.panel)
    }

    private var analysis: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(model.analysis.enumerated()), id: \.offset) { _, item in
                rule
                if let timeline = item.timeline {
                    HStack(spacing: 10) {
                        if model.analysis.count > 1 {
                            Text(verbatim: item.input.map { URL(fileURLWithPath: $0).lastPathComponent } ?? timeline.name)
                                .fontWeight(.medium).lineLimit(1)
                        }
                        Text("Tracks: \(timeline.tracks.count)")
                        Text("Media Files: \(timeline.sources.count)")
                        Text("Duration: \(durationLabel(timeline.duration))")
                        Text("Unresolved: \(timeline.unresolved.count)")
                            .foregroundStyle(timeline.unresolved.isEmpty ? ConsoleTheme.ink : ConsoleTheme.warning)
                        if model.analysis.count > 1 {
                            Text(verbatim: timeline.timecodeLabel ?? language.text("Unavailable"))
                            Text(verbatim: frameRateLabel(item.referenceVideo?.frameRate ?? timeline.frameRate))
                        }
                        Spacer(minLength: 0)
                        if item.status != "Success" { StatusText(status: item.status, language: language) }
                    }
                    .font(.system(size: 12))
                    .monospacedDigit()
                    if timeline.format == "FCPXML" {
                        if item.audioOnly == true {
                            Text("Audio only · Add a reference video if needed.")
                                .font(.callout).foregroundStyle(ConsoleTheme.secondary)
                        }
                        DisclosureGroup("Audio Tracks") {
                            ForEach(Array(timeline.tracks.enumerated()), id: \.offset) { _, track in
                                HStack(spacing: 12) {
                                    Text(verbatim: track.name).textSelection(.enabled)
                                    Spacer()
                                    switch track.channels {
                                    case 1: Text("Mono")
                                    case 2: Text("Stereo")
                                    case let count?: Text("\(count) channels")
                                    case nil: Text("Unavailable")
                                    }
                                    Text("\(track.clips.count) clips").monospacedDigit()
                                }
                                .font(.callout).padding(.vertical, 2)
                            }
                        }
                    }
                    mediaProblems(timeline.unresolved)
                    warnings(timeline.warnings)
                } else {
                    HStack {
                        if let input = item.input { Text(verbatim: URL(fileURLWithPath: input).lastPathComponent) }
                        Spacer()
                        StatusText(status: item.status, language: language)
                    }
                }
                if let error = item.error ?? item.referenceVideoError {
                    Text(verbatim: error).foregroundStyle(ConsoleTheme.error).textSelection(.enabled)
                }
                conversionIssues(item.issues ?? [])
            }
        }
    }

    private var footer: some View {
        VStack(alignment: .leading, spacing: 7) {
            if model.busy {
                let title = language.text(model.progressTitle)
                HStack(spacing: 8) {
                    Text(verbatim: title).fontWeight(.medium)
                    if let progress = model.progress {
                        Text(verbatim: URL(fileURLWithPath: progress.input).lastPathComponent)
                            .foregroundStyle(ConsoleTheme.secondary).lineLimit(1)
                    }
                    Spacer()
                    if let progress = model.progress, progress.total > 0 {
                        Text(verbatim: "\(progress.done) / \(progress.total)").monospacedDigit()
                    }
                }
                if let progress = model.progress, progress.total > 0 {
                    ProgressView(value: Double(progress.done), total: Double(progress.total))
                        .accessibilityLabel(title)
                } else {
                    ProgressView().progressViewStyle(.linear).accessibilityLabel(title)
                }
            } else if let message = model.message ?? model.setupIssue {
                Text(verbatim: language.text(message))
                    .font(.system(size: 12)).foregroundStyle(ConsoleTheme.secondary).lineLimit(2)
            }
            if model.dryAudioReviewRequired && !model.busy {
                Toggle("Export dry audio without the listed effects", isOn: $model.acceptDryAudio)
            }
            HStack(spacing: 14) {
                Text("Destination")
                ConsoleFileControl(files: model.output.map { [$0] } ?? [], action: "Choose Folder…",
                                   emptyTitle: language.text("Choose Folder…"),
                                   select: {
                                       if let folder = selectFiles(folders: true, createFolders: true).first {
                                           model.output = folder
                                       }
                                   }, remove: { _ in model.output = nil },
                                   extraAction: { if let output = model.output { NSWorkspace.shared.open(output) } },
                                   showsPath: true)
                    .disabled(model.busy)
                Button {
                    advanced.toggle()
                } label: {
                    Label("Advanced", systemImage: "triangle.fill")
                        .imageScale(.small)
                        .labelStyle(DisclosureLabelStyle(expanded: advanced))
                }
                .buttonStyle(.plain)
                .disabled(model.busy)
                .accessibilityValue(language.text(advanced ? "Expanded" : "Collapsed"))
                .popover(isPresented: $advanced, arrowEdge: .top) { advancedSettings }
                if model.busy {
                    Button(action: model.cancel) {
                        Text("Cancel").frame(minWidth: 82)
                    }
                    .disabled(model.cancelling)
                } else {
                    Button(action: model.convert) { Text("Convert").frame(minWidth: 82) }
                        .buttonStyle(ConsoleButtonStyle(primary: true))
                        .keyboardShortcut(.defaultAction)
                        .disabled(model.setupIssue != nil)
                }
            }
        }
    }

    private var results: some View {
        VStack(alignment: .leading, spacing: 10) {
            heading { Text("Conversion Results") }
            ForEach(Array(model.conversion.enumerated()), id: \.offset) { _, item in
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        if let input = item.input {
                            Text(verbatim: URL(fileURLWithPath: input).lastPathComponent).font(.headline)
                        }
                        Spacer()
                        StatusText(status: item.status, language: language)
                    }
                    if let error = item.error {
                        Text(verbatim: error).foregroundStyle(ConsoleTheme.error).textSelection(.enabled)
                    }
                    mediaProblems(item.unresolved ?? [])
                    conversionIssues(item.issues ?? [])
                    warnings(item.warnings ?? [])
                    if let exports = item.exports {
                        if let stem = exports["stems"] {
                            exportRow(item.audioOnly == true ? "WAV Stems" : "Video + WAV Stems", result: stem)
                        }
                        if let als = exports["als"] { exportRow("Ableton Live Project", result: als) }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    @ViewBuilder private func conversionIssues(_ issues: [FCPXMLIssue]) -> some View {
        if !issues.isEmpty {
            VStack(alignment: .leading, spacing: 5) {
                ForEach(Array(issues.enumerated()), id: \.offset) { _, issue in
                    VStack(alignment: .leading, spacing: 3) {
                        HStack {
                            Text(issue.severity == "blocking" ? "Conversion Blocked" : "Audio Effects Omitted")
                                .fontWeight(.medium)
                            if let clip = issue.clip { Text(verbatim: clip) }
                            if let timecode = issue.timecode {
                                Text(verbatim: timecode).monospacedDigit()
                            } else if let position = issue.position {
                                Text(verbatim: durationLabel(position)).monospacedDigit()
                            }
                        }
                        if let reason = issue.reason ?? issue.error {
                            Text(verbatim: reason).foregroundStyle(ConsoleTheme.secondary)
                        }
                    }
                    .textSelection(.enabled)
                    .foregroundStyle(issue.severity == "blocking" ? ConsoleTheme.error : ConsoleTheme.warning)
                }
            }
            .font(.callout)
        }
    }

    private func exportRow(_ title: LocalizedStringKey, result: ExportSummary) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 8) {
                Text(title).font(.headline)
                StatusText(status: result.status, language: language)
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
                    StatusText(status: verification.status, language: language)
                    if let error = verification.error { Text(verbatim: error).textSelection(.enabled) }
                }
                .font(.callout)
            }
            if let error = result.error { Text(verbatim: error).foregroundStyle(ConsoleTheme.error).textSelection(.enabled) }
            warnings(result.warnings ?? [])
        }
    }

    @ViewBuilder private func warnings(_ warnings: [String]) -> some View {
        ForEach(Array(warnings.enumerated()), id: \.offset) { _, warning in
            Label { Text(verbatim: warning).textSelection(.enabled) } icon: {
                Image(systemName: "exclamationmark.triangle")
            }
            .font(.callout)
            .foregroundStyle(ConsoleTheme.secondary)
        }
    }

    @ViewBuilder private func mediaProblems(_ issues: [MediaIssue]) -> some View {
        if !issues.isEmpty {
            DisclosureGroup("Media Issues") {
                ForEach(Array(issues.enumerated()), id: \.offset) { _, issue in
                    VStack(alignment: .leading, spacing: 3) {
                        Text(verbatim: issue.locator).textSelection(.enabled)
                        Text(verbatim: issue.error ?? issue.status).foregroundStyle(ConsoleTheme.secondary)
                        if let count = issue.shotCount, let position = issue.firstPosition {
                            Text("Affected shots: \(count) · First position: \(position) s")
                                .font(.caption).foregroundStyle(ConsoleTheme.secondary).textSelection(.enabled)
                        }
                        ForEach(issue.candidates ?? [], id: \.self) { path in
                            Text(verbatim: path).font(.caption).textSelection(.enabled)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, 3)
                }
            }
            .foregroundStyle(ConsoleTheme.warning)
        }
    }

    private func chooseProjects() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = true
        panel.treatsFilePackagesAsDirectories = false
        panel.allowedContentTypes = Self.projectTypes
        panel.begin { response in
            if response == .OK { model.addProjects(panel.urls) }
        }
    }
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
        return seconds.formatted(.number.precision(.fractionLength(0...3)).locale(language.locale)) + " s"
    }

    private func frameRateLabel(_ value: String?) -> String {
        guard let value else { return language.text("Unavailable") }
        guard let fps = rational(value) else { return value }
        return fps.formatted(.number.precision(.fractionLength(0...3)).locale(language.locale)) + " fps"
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
    let language: InterfaceLanguage

    var body: some View {
        Text(verbatim: displayStatus(status, language: language))
            .fontWeight(.medium)
            .foregroundStyle(status == "Failed" ? ConsoleTheme.error :
                             status == "Partial Success" ? ConsoleTheme.warning : ConsoleTheme.secondary)
    }
}

private struct DisclosureLabelStyle: LabelStyle {
    let expanded: Bool

    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 6) {
            configuration.icon.rotationEffect(.degrees(expanded ? 180 : 90))
            configuration.title
        }
    }
}
