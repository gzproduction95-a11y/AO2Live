import CoreGraphics
import CoreText
import Foundation
import ImageIO
import UniformTypeIdentifiers

let colorSpace = CGColorSpace(name: CGColorSpace.sRGB)!
let plate = CGMutablePath()
plate.move(to: CGPoint(x: 86, y: 300))
plate.addCurve(to: CGPoint(x: 300, y: 86),
               control1: CGPoint(x: 86, y: 146), control2: CGPoint(x: 146, y: 86))
plate.addLine(to: CGPoint(x: 724, y: 86))
plate.addCurve(to: CGPoint(x: 938, y: 300),
               control1: CGPoint(x: 878, y: 86), control2: CGPoint(x: 938, y: 146))
plate.addLine(to: CGPoint(x: 938, y: 724))
plate.addCurve(to: CGPoint(x: 724, y: 938),
               control1: CGPoint(x: 938, y: 878), control2: CGPoint(x: 878, y: 938))
plate.addLine(to: CGPoint(x: 300, y: 938))
plate.addCurve(to: CGPoint(x: 86, y: 724),
               control1: CGPoint(x: 146, y: 938), control2: CGPoint(x: 86, y: 878))
plate.closeSubpath()

let fontName = "Futura-Medium"
let face = CTFontCreateWithName(fontName as CFString, 480, nil)
guard CTFontCopyPostScriptName(face) as String == fontName else {
    FileHandle.standardError.write(Data("The macOS Futura Medium font is required to render AppIcon.\n".utf8))
    exit(1)
}
let wordmark = CTLineCreateWithAttributedString(NSAttributedString(string: "AO", attributes: [
    NSAttributedString.Key(kCTFontAttributeName as String): face,
    NSAttributedString.Key(kCTKernAttributeName as String): 9,
    NSAttributedString.Key(kCTForegroundColorAttributeName as String):
        CGColor(srgbRed: 0.975, green: 0.975, blue: 0.961, alpha: 1)
]))
let wordmarkBounds = CTLineGetBoundsWithOptions(wordmark, .useGlyphPathBounds)

let graphite = CGGradient(colorsSpace: colorSpace, colors: [
    CGColor(srgbRed: 0.19, green: 0.20, blue: 0.22, alpha: 1),
    CGColor(srgbRed: 0.12, green: 0.125, blue: 0.14, alpha: 1)
] as CFArray, locations: [0, 1])!

func render(size: Int) -> CGImage {
    let canvas = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8,
                           bytesPerRow: 0, space: colorSpace,
                           bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    let scale = CGFloat(size) / 1024
    canvas.scaleBy(x: scale, y: scale)

    canvas.saveGState()
    canvas.addPath(plate)
    canvas.clip()
    canvas.drawLinearGradient(graphite, start: CGPoint(x: 512, y: 938),
                              end: CGPoint(x: 512, y: 86), options: [])
    canvas.setStrokeColor(CGColor(srgbRed: 0.40, green: 0.41, blue: 0.43, alpha: 0.7))
    canvas.setLineWidth(7)
    canvas.addPath(plate)
    canvas.strokePath()
    canvas.restoreGState()

    let wordmarkScale = 330 / wordmarkBounds.height
    canvas.translateBy(x: 512 - wordmarkBounds.midX * wordmarkScale,
                       y: 512 - wordmarkBounds.midY * wordmarkScale)
    canvas.scaleBy(x: wordmarkScale, y: wordmarkScale)
    CTLineDraw(wordmark, canvas)
    return canvas.makeImage()!
}

let iconset = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
try FileManager.default.createDirectory(at: iconset, withIntermediateDirectories: true)
for points in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let suffix = scale == 1 ? "" : "@2x"
        let file = iconset.appending(path: "icon_\(points)x\(points)\(suffix).png")
        let destination = CGImageDestinationCreateWithURL(
            file as CFURL, UTType.png.identifier as CFString, 1, nil
        )!
        CGImageDestinationAddImage(destination, render(size: points * scale), nil)
        guard CGImageDestinationFinalize(destination) else {
            throw CocoaError(.fileWriteUnknown, userInfo: [NSURLErrorKey: file])
        }
    }
}
