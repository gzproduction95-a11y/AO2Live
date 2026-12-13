import Foundation

enum InterfaceLanguage: String, CaseIterable {
    case english = "en"
    case simplifiedChinese = "zh-Hans"

    var name: String {
        switch self {
        case .english: "English"
        case .simplifiedChinese: "简体中文"
        }
    }

    var locale: Locale { Locale(identifier: rawValue) }

    var bundle: Bundle {
        Bundle.main.url(forResource: rawValue, withExtension: "lproj")
            .flatMap(Bundle.init(url:)) ?? .main
    }

    func text(_ key: String.LocalizationValue) -> String {
        String(localized: key, bundle: bundle, locale: locale)
    }
}
