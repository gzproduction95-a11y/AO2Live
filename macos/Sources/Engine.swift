import Darwin
import Foundation

struct EngineProgress: Decodable, Sendable {
    let phase: String
    let input: String
    let mode: String?
    let done: Int
    let total: Int
}

struct EngineResult: Sendable {
    let statusCode: Int32
    let stdout: Data
    let stderr: String
}

struct EngineRunner: Sendable {
    let executableURL: URL

    static func bundled() -> Self {
        let resources = Bundle.main.resourceURL ??
            Bundle.main.bundleURL.appendingPathComponent("Contents/Resources", isDirectory: true)
        return Self(executableURL: resources.appendingPathComponent("Engine/sessionconvert"))
    }

    func run(
        arguments: [String],
        progress: @escaping @Sendable (EngineProgress) -> Void
    ) async throws -> EngineResult {
        let execution = EngineExecution()
        return try await withTaskCancellationHandler {
            try Task.checkCancellation()
            guard FileManager.default.isExecutableFile(atPath: executableURL.path) else {
                throw EngineError.unavailable(executableURL)
            }
            let process = Process()
            let output = Pipe()
            let diagnostics = Pipe()
            process.executableURL = executableURL
            process.arguments = arguments
            process.standardInput = FileHandle.nullDevice
            process.standardOutput = output
            process.standardError = diagnostics
            try execution.start(process)
            defer { execution.clear() }

            async let capturedOutput = readInBackground {
                try readOutput(output.fileHandleForReading)
            }
            async let capturedDiagnostics = readInBackground {
                try readDiagnostics(diagnostics.fileHandleForReading, progress: progress)
            }
            let status = await terminationStatus(process)
            let (stdout, stderr) = await (capturedOutput, capturedDiagnostics)
            if Task.isCancelled {
                guard let data = try? stdout.get(), !data.isEmpty else { throw CancellationError() }
                return EngineResult(statusCode: status, stdout: data, stderr: (try? stderr.get()) ?? "")
            }
            return EngineResult(statusCode: status, stdout: try stdout.get(), stderr: try stderr.get())
        } onCancel: {
            execution.cancel()
        }
    }
}

private enum EngineError: LocalizedError {
    case unavailable(URL)
    case responseTooLarge

    var errorDescription: String? {
        switch self {
        case .unavailable(let url):
            String(localized: "The conversion engine is missing or cannot be run at \(url.path).")
        case .responseTooLarge:
            String(localized: "The conversion engine response exceeds 128 MiB.")
        }
    }
}

// Cancellation may arrive on any thread, including before Process.run() returns.
private final class EngineExecution: @unchecked Sendable {
    private let lock = NSLock()
    private var process: Process?
    private var cancelled = false

    func start(_ process: Process) throws {
        try lock.withLock {
            if cancelled {
                throw CancellationError()
            }
            try process.run()
            self.process = process
        }
    }

    func cancel() {
        lock.withLock {
            cancelled = true
            if let process, process.isRunning {
                process.terminate()
            }
        }
    }

    func clear() {
        lock.withLock { process = nil }
    }
}

private func terminationStatus(_ process: Process) async -> Int32 {
    await withCheckedContinuation { continuation in
        process.terminationHandler = { finished in
            continuation.resume(returning: finished.terminationStatus)
        }
    }
}

private func readInBackground<Value: Sendable>(
    _ read: @escaping @Sendable () throws -> Value
) async -> Result<Value, Error> {
    await withCheckedContinuation { continuation in
        DispatchQueue.global(qos: .userInitiated).async {
            continuation.resume(returning: Result(catching: read))
        }
    }
}

private let chunkSize = 32 * 1024
private let outputLimit = 128 * 1024 * 1024
private let diagnosticLimit = 256 * 1024
private let diagnosticLineLimit = 64 * 1024

private func drain(_ handle: FileHandle, consume: (ArraySlice<UInt8>) -> Void) throws {
    defer { try? handle.close() }
    let descriptor = handle.fileDescriptor
    var buffer = [UInt8](repeating: 0, count: chunkSize)
    // A pipe can deliver a progress line while the encoder continues working.
    while true {
        let count = buffer.withUnsafeMutableBytes { bytes in
            Darwin.read(descriptor, bytes.baseAddress, bytes.count)
        }
        if count < 0 {
            let error = errno
            if error == EINTR { continue }
            throw POSIXError(POSIXErrorCode(rawValue: error) ?? .EIO)
        }
        if count == 0 { return }
        consume(buffer.prefix(count))
    }
}

private func readOutput(_ handle: FileHandle) throws -> Data {
    var output = Data()
    var truncated = false
    try drain(handle) { chunk in
        if chunk.count <= outputLimit - output.count && !truncated {
            output.append(contentsOf: chunk)
        } else {
            // Keep draining so the child can write its final response and exit.
            truncated = true
        }
    }
    if truncated {
        throw EngineError.responseTooLarge
    }
    return output
}

private func readDiagnostics(
    _ handle: FileHandle,
    progress: (EngineProgress) -> Void
) throws -> String {
    let decoder = JSONDecoder()
    var diagnostics = Data()
    var line = Data()
    var longLine = false
    var truncated = false

    func finishLine(hasNewline: Bool) {
        if !longLine, line.first == 0x7B, let event = try? decoder.decode(EngineProgress.self, from: line) {
            progress(event)
        } else {
            let space = diagnosticLimit - diagnostics.count
            diagnostics.append(line.prefix(space))
            if hasNewline, diagnostics.count < diagnosticLimit {
                diagnostics.append(0x0A)
            }
            truncated = truncated || longLine || line.count + (hasNewline ? 1 : 0) > space
        }
        line.removeAll(keepingCapacity: true)
        longLine = false
    }

    try drain(handle) { chunk in
        var start = chunk.startIndex
        while start < chunk.endIndex {
            let newline = chunk[start...].firstIndex(of: 0x0A)
            let part = chunk[start..<(newline ?? chunk.endIndex)]
            let space = diagnosticLineLimit - line.count
            line.append(contentsOf: part.prefix(space))
            longLine = longLine || part.count > space
            guard let newline else { break }
            finishLine(hasNewline: true)
            start = newline + 1
        }
    }
    if !line.isEmpty {
        finishLine(hasNewline: false)
    }
    let text = String(decoding: diagnostics, as: UTF8.self)
    return truncated ? text + "\n" + String(localized: "[Engine diagnostics truncated]") + "\n" : text
}
