import Foundation

#if os(macOS)

private struct VocabularyBlockLocation {
    let keyLine: Int
    let endLine: Int
    let keyIndent: String
    let childIndent: String
}

private enum VocabularyBlockSearch {
    case found(VocabularyBlockLocation)
    case absent(insertAt: Int?, keyIndent: String)
    case unsupported(String)
}

/// Разбор и безопасная пересборка секции `sufler.vocabulary` в `config.yaml` (№1211).
enum VocabularyYAMLCodec {
    static var unsupportedFormatText: String {
        L.t("Словарь vocabulary в config.yaml записан в сложной форме — отредактируйте файл вручную.",
            "The vocabulary block in config.yaml uses an advanced YAML form — edit the file by hand.",
            "config.yaml 中的 vocabulary 格式较复杂——请手动编辑该文件。")
    }

    static func parse(in text: String, fileData: Data? = nil) -> VocabularyLoadOutcome {
        let data = fileData ?? Data(text.utf8)
        let lines = text.components(separatedBy: "\n")
        switch locateBlock(in: lines) {
        case .absent:
            return .loaded(VocabularySnapshot(entries: [], fileData: data))
        case .unsupported(let reason):
            return .unsupported(reason)
        case .found(let loc):
            let headerRest = afterColon(lines[loc.keyLine], key: "vocabulary")
            if isEmptyFlowMap(headerRest) {
                return .loaded(VocabularySnapshot(entries: [], fileData: data))
            }
            var entries: [VocabularyEntry] = []
            var seen: Set<String> = []
            for idx in (loc.keyLine + 1)..<loc.endLine {
                let raw = lines[idx].trimmingCharacters(in: CharacterSet(charactersIn: "\r"))
                let trimmed = raw.trimmingCharacters(in: .whitespaces)
                if trimmed.isEmpty || trimmed.hasPrefix("#") { continue }
                guard let pair = parseMappingLine(trimmed) else {
                    return .unsupported(unsupportedFormatText)
                }
                if seen.contains(pair.0) {
                    return .unsupported(unsupportedFormatText)
                }
                seen.insert(pair.0)
                entries.append(VocabularyEntry(wrong: pair.0, right: pair.1))
            }
            return .loaded(VocabularySnapshot(entries: entries, fileData: data))
        }
    }

    static func replacing(_ pairs: [(String, String)], in text: String) -> AppSettings.CASText {
        let crlf = text.contains("\r\n")
        let eol = crlf ? "\r\n" : "\n"
        var lines = text.components(separatedBy: "\n").map {
            $0.hasSuffix("\r") ? String($0.dropLast()) : $0
        }

        switch locateBlock(in: lines) {
        case .unsupported(let reason):
            return .unsupported(reason)
        case .found(let loc):
            let replacement = renderedBlock(
                pairs, keyIndent: loc.keyIndent, childIndent: loc.childIndent)
            lines.replaceSubrange(loc.keyLine..<loc.endLine, with: replacement)
            return .text(lines.joined(separator: eol))
        case .absent(let insertAt, let keyIndent):
            let replacement = renderedBlock(
                pairs, keyIndent: keyIndent, childIndent: keyIndent + "  ")
            if let insertAt {
                lines.insert(contentsOf: replacement, at: insertAt)
                return .text(lines.joined(separator: eol))
            }
            var body = lines.joined(separator: eol)
            if !body.isEmpty && !body.hasSuffix(eol) { body += eol }
            let block = (["sufler:"] + replacement).joined(separator: eol)
            return .text(body + block + eol)
        }
    }

    private static func locateBlock(in rawLines: [String]) -> VocabularyBlockSearch {
        let lines = rawLines.map { $0.hasSuffix("\r") ? String($0.dropLast()) : $0 }
        switch AppSettings.suflerSection(in: lines) {
        case .unsupported(let reason):
            return .unsupported(reason)
        case .absent:
            if lines.joined(separator: "\n").contains("sufler") {
                return .unsupported(L.t(
                    "Секция sufler записана непривычно — поправьте config.yaml руками.",
                    "The sufler section has an unusual form — edit config.yaml by hand.",
                    "sufler 段格式不常见——请手动编辑 config.yaml。"))
            }
            return .absent(insertAt: nil, keyIndent: "  ")
        case .found(let header, let end, let indent):
            var keyMatches: [Int] = []
            for idx in (header + 1)..<end {
                let line = lines[idx]
                guard line.hasPrefix(indent) else { continue }
                let afterIndent = line.dropFirst(indent.count)
                guard !afterIndent.hasPrefix(" "), !afterIndent.hasPrefix("\t") else { continue }
                switch classifyVocabularyKey(String(afterIndent)) {
                case .canonical: keyMatches.append(idx)
                case .unsupportedForm: return .unsupported(unsupportedFormatText)
                case .other: break
                }
            }
            if keyMatches.count > 1 { return .unsupported(unsupportedFormatText) }
            guard let keyLine = keyMatches.last else {
                return .absent(insertAt: end, keyIndent: indent)
            }
            return inspectChildren(lines: lines, keyLine: keyLine, sectionEnd: end, indent: indent)
        }
    }

    private enum KeyKind {
        case canonical
        case unsupportedForm
        case other
    }

    private static func classifyVocabularyKey(_ afterIndent: String) -> KeyKind {
        if afterIndent == "vocabulary:"
            || afterIndent.hasPrefix("vocabulary: ")
            || afterIndent.hasPrefix("vocabulary:\t") {
            return .canonical
        }
        if afterIndent.hasPrefix("vocabulary:") {
            return .unsupportedForm
        }
        for quoted in ["\"vocabulary\"", "'vocabulary'"] where afterIndent.hasPrefix(quoted) {
            let tail = afterIndent.dropFirst(quoted.count).drop(while: { $0 == " " || $0 == "\t" })
            if tail.hasPrefix(":") { return .unsupportedForm }
        }
        if afterIndent.hasPrefix("vocabulary") {
            let rest = afterIndent.dropFirst("vocabulary".count)
            if let first = rest.first, first == " " || first == "\t" {
                let tail = rest.drop(while: { $0 == " " || $0 == "\t" })
                if tail.hasPrefix(":") { return .unsupportedForm }
            }
        }
        return .other
    }

    private static func inspectChildren(
        lines: [String], keyLine: Int, sectionEnd: Int, indent: String
    ) -> VocabularyBlockSearch {
        let rest = afterColon(lines[keyLine], key: "vocabulary")
        var blockEnd = keyLine + 1
        var childIndent: String?
        var idx = keyLine + 1
        while idx < sectionEnd {
            let line = lines[idx]
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.isEmpty || trimmed.hasPrefix("#") { idx += 1; continue }
            let lead = String(line.prefix(while: { $0 == " " || $0 == "\t" }))
            if lead.contains("\t") { return .unsupported(unsupportedFormatText) }
            if lead.count <= indent.count { break }
            if childIndent == nil {
                childIndent = lead
            } else if lead != childIndent {
                return .unsupported(unsupportedFormatText)
            }
            blockEnd = idx + 1
            idx += 1
        }
        if isEmptyFlowMap(rest) {
            if blockEnd > keyLine + 1 { return .unsupported(unsupportedFormatText) }
            return .found(VocabularyBlockLocation(
                keyLine: keyLine, endLine: keyLine + 1,
                keyIndent: indent, childIndent: indent + "  "))
        }
        if !rest.isEmpty && !rest.hasPrefix("#") { return .unsupported(unsupportedFormatText) }
        return .found(VocabularyBlockLocation(
            keyLine: keyLine, endLine: blockEnd,
            keyIndent: indent, childIndent: childIndent ?? (indent + "  ")))
    }

    private static func afterColon(_ line: String, key: String) -> String {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.hasPrefix(key + ":") else { return "" }
        return String(trimmed.dropFirst(key.count + 1)).trimmingCharacters(in: .whitespaces)
    }

    private static func isEmptyFlowMap(_ rest: String) -> Bool {
        guard rest.hasPrefix("{}") else { return false }
        let tail = rest.dropFirst(2).trimmingCharacters(in: .whitespaces)
        return tail.isEmpty || tail.hasPrefix("#")
    }

    private static let plainKeywords: Set<String> = [
        "null", "~", "true", "false", "yes", "no", "on", "off", "<<", "=",
    ]
    private static let plainDisallowedLead: Set<Character> = [
        "?", ":", "-", "+", ".", "~", "[", "]", "{", "}", ",", "&", "*", "!", "|", ">", "%", "@", "`",
    ]

    private static func parseMappingLine(_ trimmed: String) -> (String, String)? {
        guard !trimmed.hasPrefix("- "), !trimmed.hasPrefix("&"), !trimmed.hasPrefix("*") else {
            return nil
        }
        guard let (key, afterKey) = parseScalarPrefix(trimmed, stopAtColon: true) else {
            return nil
        }
        let rest = afterKey.drop(while: { $0 == " " })
        guard rest.hasPrefix(":") else { return nil }
        let afterColon = rest.dropFirst()
        guard let sep = afterColon.first, sep == " " || sep == "\t" else { return nil }
        let rawValue = afterColon.drop(while: { $0 == " " || $0 == "\t" })
        if rawValue.isEmpty || rawValue.hasPrefix("#") { return nil }
        guard let (value, tail) = parseScalarPrefix(String(rawValue), stopAtColon: false) else {
            return nil
        }
        let cleanTail = tail.trimmingCharacters(in: .whitespaces)
        guard cleanTail.isEmpty || cleanTail.hasPrefix("#") else { return nil }
        return (key, value)
    }

    private static func parseScalarPrefix(_ text: String, stopAtColon: Bool) -> (String, Substring)? {
        guard let first = text.first else { return nil }
        if first == "\"" { return parseDoubleQuoted(text) }
        if first == "'" { return parseSingleQuoted(text) }
        if stopAtColon {
            guard let colon = text.firstIndex(of: ":") else { return nil }
            let key = text[..<colon].trimmingCharacters(in: .whitespaces)
            guard isSafePlainScalar(key) else { return nil }
            return (key, text[colon...])
        }
        guard !text.contains("\t") else { return nil }
        let rawVal: String
        let tail: Substring
        if let hash = text.range(of: " #") {
            rawVal = text[..<hash.lowerBound].trimmingCharacters(in: .whitespaces)
            tail = text[hash.lowerBound...]
        } else {
            rawVal = text.trimmingCharacters(in: .whitespaces)
            tail = text[text.endIndex...]
        }
        guard isSafePlainScalar(rawVal) else { return nil }
        return (rawVal, tail)
    }

    private static func isSafePlainScalar(_ value: String) -> Bool {
        guard let first = value.first else { return false }
        if plainDisallowedLead.contains(first) { return false }
        if first.isASCII && first.isNumber { return false }
        if plainKeywords.contains(value.lowercased()) { return false }
        if value.contains(":") || value.contains("#") || value.contains("\t") { return false }
        return true
    }

    private static func parseDoubleQuoted(_ text: String) -> (String, Substring)? {
        var idx = text.index(after: text.startIndex)
        var out = ""
        while idx < text.endIndex {
            let ch = text[idx]
            if ch == "\\" {
                let next = text.index(after: idx)
                guard next < text.endIndex else { return nil }
                switch text[next] {
                case "\"": out.append("\"")
                case "\\": out.append("\\")
                case "t": out.append("\t")
                default: return nil
                }
                idx = text.index(after: next)
                continue
            }
            if ch == "\"" { return (out, text[text.index(after: idx)...]) }
            out.append(ch)
            idx = text.index(after: idx)
        }
        return nil
    }

    private static func parseSingleQuoted(_ text: String) -> (String, Substring)? {
        var idx = text.index(after: text.startIndex)
        var out = ""
        while idx < text.endIndex {
            let ch = text[idx]
            if ch == "'" {
                let next = text.index(after: idx)
                if next < text.endIndex, text[next] == "'" {
                    out.append("'")
                    idx = text.index(after: next)
                    continue
                }
                return (out, text[next...])
            }
            out.append(ch)
            idx = text.index(after: idx)
        }
        return nil
    }

    private static func renderedBlock(
        _ pairs: [(String, String)], keyIndent: String, childIndent: String
    ) -> [String] {
        if pairs.isEmpty { return ["\(keyIndent)vocabulary: {}"] }
        var out = ["\(keyIndent)vocabulary:"]
        for (wrong, right) in pairs {
            out.append("\(childIndent)\(yamlDoubleQuoted(wrong)): \(yamlDoubleQuoted(right))")
        }
        return out
    }

    private static func yamlDoubleQuoted(_ value: String) -> String {
        var escaped = "\""
        for ch in value {
            switch ch {
            case "\\": escaped += "\\\\"
            case "\"": escaped += "\\\""
            case "\t": escaped += "\\t"
            default: escaped.append(ch)
            }
        }
        escaped.append("\"")
        return escaped
    }
}

#endif
