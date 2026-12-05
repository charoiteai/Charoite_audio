import Foundation

extension AppSettings {
    /// Найти исходную папку встроенного демо-графа с приоритетом языка UI
    /// (`demo/graph_en` / `demo/graph_zh` → `demo/graph`), сначала в папке данных,
    /// затем в корне кода. Проверяет, что по пути действительно директория.
    static func demoGraphSource(
        lang: String = L.lang,
        dataRoot: URL? = nil,
        codeRoot: URL? = nil,
        fm: FileManager = .default
    ) -> (relativePath: String, url: URL)? {
        let data = (dataRoot ?? charoiteRoot).standardizedFileURL
        let code = (codeRoot ?? self.codeRoot).standardizedFileURL
        let preferred: String = switch lang {
        case "en": "demo/graph_en"
        case "zh": "demo/graph_zh"
        default: "demo/graph"
        }
        let rels = preferred == "demo/graph" ? ["demo/graph"] : [preferred, "demo/graph"]
        let bases = data.path == code.path ? [data] : [data, code]
        for rel in rels {
            for base in bases {
                let candidate = base.appendingPathComponent(rel, isDirectory: true).standardizedFileURL
                var isDir: ObjCBool = false
                if fm.fileExists(atPath: candidate.path, isDirectory: &isDir),
                   isDir.boolValue,
                   ((try? fm.contentsOfDirectory(atPath: candidate.path)) ?? []).isEmpty == false {
                    return (rel, candidate)
                }
            }
        }
        return nil
    }

    /// Проверяет, лежит ли путь внутри бандла приложения (`.app`):
    /// писать `graph_dir` внутрь подписанного `.app` запрещено (ломает подпись и TCC).
    static func isInsideAppBundle(_ url: URL, bundleURL: URL = Bundle.main.bundleURL) -> Bool {
        let target = url.resolvingSymlinksInPath().standardizedFileURL
        let bundle = bundleURL.resolvingSymlinksInPath().standardizedFileURL.path
        if bundle.hasSuffix(".app"), target.path == bundle || target.path.hasPrefix(bundle + "/") {
            return true
        }
        return target.pathComponents.contains { $0.hasSuffix(".app") }
    }

    /// Подготовить записываемую копию демо-графа в папке данных пользователя.
    ///
    /// В бандловой поставке `demo/` лежит в `Contents/Resources/charoite/demo/`
    /// (read-only + подписанный `.app`). Копируем выбранный шаблон в
    /// `dataRoot/demo/graph*` с правами 0700/0600, чтобы никогда не писать внутрь бандла.
    static func materializeDemoGraph(
        lang: String = L.lang,
        dataRoot: URL? = nil,
        codeRoot: URL? = nil,
        bundleURL: URL = Bundle.main.bundleURL,
        fm: FileManager = .default
    ) -> URL? {
        let data = (dataRoot ?? charoiteRoot).standardizedFileURL
        guard let source = demoGraphSource(lang: lang, dataRoot: data, codeRoot: codeRoot, fm: fm) else {
            return nil
        }
        let dest = data.appendingPathComponent(source.relativePath, isDirectory: true).standardizedFileURL
        guard !isInsideAppBundle(dest, bundleURL: bundleURL) else { return nil }

        var isDir: ObjCBool = false
        if fm.fileExists(atPath: dest.path, isDirectory: &isDir) {
            guard isDir.boolValue, fm.isWritableFile(atPath: dest.path) else { return nil }
            let existing = (try? fm.contentsOfDirectory(atPath: dest.path)) ?? []
            if !existing.isEmpty {
                hardenTreePermissions(at: dest, fm: fm)
                return dest
            }
            // Папка есть, но пуста — наполняем из шаблона без затирания каталога.
            guard source.url.standardizedFileURL.path != dest.path else { return nil }
            do {
                for entry in try fm.contentsOfDirectory(atPath: source.url.path) {
                    try fm.copyItem(at: source.url.appendingPathComponent(entry),
                                    to: dest.appendingPathComponent(entry))
                }
                hardenTreePermissions(at: dest, fm: fm)
                return dest
            } catch {
                return nil
            }
        }

        let parent = dest.deletingLastPathComponent()
        guard fm.createPrivateDirectory(at: parent) else { return nil }
        let staging = parent.appendingPathComponent(".\(dest.lastPathComponent).tmp-\(UUID().uuidString)",
                                                  isDirectory: true)
        do {
            try fm.copyItem(at: source.url, to: staging)
            hardenTreePermissions(at: staging, fm: fm)
            try fm.moveItem(at: staging, to: dest)
            return dest
        } catch {
            try? fm.removeItem(at: staging)
            return nil
        }
    }

    private static func hardenTreePermissions(at root: URL, fm: FileManager) {
        try? fm.setAttributes([.posixPermissions: PrivateFiles.dirMode], ofItemAtPath: root.path)
        guard let walker = fm.enumerator(at: root, includingPropertiesForKeys: [.isDirectoryKey]) else { return }
        for case let item as URL in walker {
            let isDir = (try? item.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) ?? false
            let mode = isDir ? PrivateFiles.dirMode : PrivateFiles.fileMode
            try? fm.setAttributes([.posixPermissions: mode], ofItemAtPath: item.path)
        }
    }
}
