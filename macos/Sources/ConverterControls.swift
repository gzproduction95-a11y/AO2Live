import SwiftUI

enum ConsoleTheme {
    static let panel = gray(0x99)
    static let titleBar = gray(0x65)
    static let title = gray(0xEF)
    static let field = gray(0xCE)
    static let idle = gray(0xAE)
    static let edge = gray(0x37)
    static let rule = gray(0x64)
    static let ink = gray(0x17)
    static let secondary = gray(0x30)
    static let amber = Color(red: 0.98, green: 0.74, blue: 0.29)
    static let cyan = Color(red: 0.15, green: 0.78, blue: 0.84)
    static let error = Color(red: 0.43, green: 0.06, blue: 0.06)
    static let warning = Color(red: 0.33, green: 0.19, blue: 0.02)

    private static func gray(_ byte: UInt8) -> Color {
        Color(white: Double(byte) / 255)
    }
}

struct ConsoleFace: ViewModifier {
    @Environment(\.isEnabled) private var enabled
    var fill: Color = ConsoleTheme.field

    func body(content: Content) -> some View {
        content
            .foregroundStyle(enabled ? ConsoleTheme.ink : ConsoleTheme.secondary)
            .padding(.horizontal, 7)
            .frame(minHeight: 24)
            .background(enabled ? fill : ConsoleTheme.idle)
            .border(ConsoleTheme.edge.opacity(enabled ? 1 : 0.6), width: 1)
            .contentShape(Rectangle())
    }
}

struct ConsoleButtonStyle: ButtonStyle {
    var primary = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .fontWeight(primary ? .semibold : .regular)
            .modifier(ConsoleFace(fill: primary ? ConsoleTheme.amber : ConsoleTheme.field))
            .brightness(configuration.isPressed ? -0.09 : 0)
    }
}

struct ConsoleSelectionLabel: View {
    let value: String

    var body: some View {
        HStack(spacing: 5) {
            Text(verbatim: value).lineLimit(1).truncationMode(.middle)
            Spacer(minLength: 2)
            Image(systemName: "triangle.fill")
                .rotationEffect(.degrees(180))
                .font(.system(size: 8))
                .accessibilityHidden(true)
        }
        .modifier(ConsoleFace())
    }
}

struct ConsoleMenu<Items: View>: View {
    let value: String
    @ViewBuilder let items: () -> Items

    var body: some View {
        Menu(content: items) {
            Text(verbatim: value).lineLimit(1).truncationMode(.middle)
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .tint(ConsoleTheme.ink)
        .padding(.trailing, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .overlay(alignment: .trailing) {
            Image(systemName: "triangle.fill")
                .rotationEffect(.degrees(180))
                .font(.system(size: 8))
                .allowsHitTesting(false)
                .accessibilityHidden(true)
        }
        .modifier(ConsoleFace())
    }
}

struct ConsolePicker<Value: Hashable>: View {
    let title: LocalizedStringKey
    @Binding var selection: Value
    let choices: [Value]
    let label: (Value) -> String
    var isAvailable: (Value) -> Bool = { _ in true }

    var body: some View {
        let value = label(selection)
        ConsoleMenu(value: value) {
            ForEach(choices, id: \.self) { choice in
                Toggle(isOn: Binding(
                    get: { selection == choice },
                    set: { _ in selection = choice }
                )) {
                    Text(verbatim: label(choice))
                }
                .toggleStyle(.automatic)
                .disabled(!isAvailable(choice))
            }
        }
        .accessibilityLabel(Text(title))
        .accessibilityValue(value)
    }
}

struct ConsoleField: View {
    let title: LocalizedStringKey
    @Binding var text: String
    var unit: LocalizedStringKey?
    @FocusState private var focused: Bool

    var body: some View {
        HStack(spacing: 8) {
            TextField(title, text: $text)
                .labelsHidden()
                .textFieldStyle(.plain)
                .monospacedDigit()
                .focused($focused)
                .modifier(ConsoleFace(fill: focused ? ConsoleTheme.cyan : ConsoleTheme.field))
                .frame(width: unit == nil ? 136 : 75)
            if let unit { Text(unit).foregroundStyle(ConsoleTheme.secondary) }
        }
    }
}

struct ConsoleToggleStyle: ToggleStyle {
    @Environment(\.isEnabled) private var enabled

    func makeBody(configuration: Configuration) -> some View {
        Button { configuration.isOn.toggle() } label: {
            HStack(spacing: 7) {
                Rectangle()
                    .fill(configuration.isOn && enabled ? ConsoleTheme.amber : ConsoleTheme.idle)
                    .frame(width: 14, height: 14)
                    .border(ConsoleTheme.edge, width: 1)
                    .overlay {
                        if configuration.isOn {
                            Image(systemName: "checkmark").font(.system(size: 9, weight: .bold))
                        }
                    }
                configuration.label
            }
            .foregroundStyle(ConsoleTheme.ink)
            .frame(minHeight: 24, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityRepresentation {
            Toggle(isOn: configuration.$isOn) { configuration.label }
                .toggleStyle(.checkbox)
        }
    }
}

struct ConsoleFileControl: View {
    let files: [URL]
    let action: LocalizedStringKey
    let emptyTitle: String
    let select: () -> Void
    let remove: (URL) -> Void
    var drop: (([URL]) -> Bool)?
    var extraAction: (() -> Void)?
    var showsPath = false
    @State private var targeted = false

    private var label: ConsoleSelectionLabel {
        ConsoleSelectionLabel(value: files.first.map { first in
            if showsPath { return first.path }
            return files.count > 1 ? "\(first.lastPathComponent) +\(files.count - 1)" : first.lastPathComponent
        } ?? emptyTitle)
    }

    var body: some View {
        if let drop {
            field.dropDestination(for: URL.self) { items, _ in drop(items) } isTargeted: { targeted = $0 }
        } else {
            field
        }
    }

    private var field: some View {
        Group {
            if files.isEmpty {
                Button(action: select) { label }
                    .buttonStyle(.plain)
                    .accessibilityLabel(Text(action))
            } else {
                ConsoleMenu(value: label.value) {
                    Button(action, action: select)
                    if let extraAction { Button("Open Output Folder", action: extraAction) }
                    else {
                        Divider()
                        ForEach(files, id: \.self) { file in
                            Button("Remove \(file.lastPathComponent)") { remove(file) }
                        }
                    }
                }
                .accessibilityLabel(Text(action))
                .accessibilityValue(label.value)
                .help(files.map(\.path).joined(separator: "\n"))
            }
        }
        .overlay {
            if targeted {
                Rectangle()
                    .inset(by: 2)
                    .strokeBorder(.black, style: StrokeStyle(lineWidth: 1, dash: [4, 3]))
                    .allowsHitTesting(false)
                    .accessibilityHidden(true)
            }
        }
    }
}
