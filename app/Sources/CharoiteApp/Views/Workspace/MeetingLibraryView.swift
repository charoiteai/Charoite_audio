import SwiftUI

#if os(macOS)

/// Библиотека встреч в master-detail: лента и результат живут рядом.
/// Поисковая находка выбирает ту же карточку, что карточка ленты.
///
/// Лента — карточки по дням (макет MOBILE_2026-08, macOS-экран 3): группы
/// «Сегодня · На этой неделе · Раньше», у карточки точка состояния,
/// длительность, участники и поручения с источником, мини-сегмент глубин
/// (Резюме · Минутки · Разбор · Стенограмма — клик открывает карточку сразу
/// на этой глубине), «собирается» — пульс, ошибка обработки — словами и с
/// повтором на месте. Разбивка и подписи — `LibraryScreenPolicy`.
///
/// Сверху — полоса недели: точки на днях с записями, клик по дню
/// превращает список в ленту дня (записи + события календаря без записи).
/// Календарь здесь не отдельный экран, а навигация по архиву: вопрос
/// «что было во вторник?» решается одним кликом, а не поиском.
struct MeetingLibraryView: View {
    @ObservedObject private var repository = MeetingRepository.shared
    @ObservedObject var navigation = WorkspaceNavigation.shared
    @ObservedObject var processing = MeetingProcessingService.shared
    @ObservedObject private var calendar = CalendarService.shared
    @AppStorage("charoite.calendarBriefs") private var calendarBriefs = false
    /// Тот же ключ, что у карточки: чип глубины в ленте открывает карточку
    /// сразу на выбранной глубине.
    @AppStorage("meetingCardDepth") var depthRaw = MeetingCardDepth.summary.rawValue
    @Environment(\.accessibilityReduceMotion) var reduceMotion
    @State private var query = ""
    @State private var hits: [MeetingSearch.Hit] = []
    @State private var isSearching = false
    /// Почему поиск не идёт; считается в `runSearch`, `body` к конфигу не ходит.
    @State private var searchReadiness: LibrarySearchReadiness?
    @State private var searchTask: Task<Void, Never>?
    /// nil — весь архив; дата — лента одного дня.
    @State private var selectedDay: Date?
    @State private var weekAnchor = Calendar.current.startOfDay(for: Date())
    @State private var dayEvents: [CalendarService.DayEvent] = []

    var body: some View {
        GeometryReader { geometry in
            // The workspace can give us only ~640 pt at its minimum width.
            // Keep both the archive and the result reachable at that size.
            if geometry.size.width < 800 {
                VSplitView {
                    libraryColumn
                        .frame(minHeight: 180, idealHeight: 260, maxHeight: 340)
                    detail
                        .frame(minHeight: 220, maxHeight: .infinity)
                }
            } else {
                HSplitView {
                    libraryColumn
                        .frame(minWidth: 300, idealWidth: 340, maxWidth: 430)
                    detail
                        .frame(minWidth: 440, maxWidth: .infinity, maxHeight: .infinity)
                }
            }
        }
        .onAppear {
            alignDayWithExplicitSelection()
            chooseDefaultIfNeeded()
            reloadDayEvents()
        }
        .onChange(of: repository.records) { _, _ in chooseDefaultIfNeeded() }
        .onChange(of: navigation.selectedMeetingID) { _, _ in
            if !searchActive { alignDayWithExplicitSelection() }
        }
        .onChange(of: navigation.externalOpenNonce) { _, _ in
            if searchActive {
                query = ""
                cancelSearch()
            }
            alignDayWithExplicitSelection()
        }
        .onChange(of: selectedDay) { _, _ in
            reloadDayEvents()
            chooseDefaultIfNeeded()
        }
        .onChange(of: calendar.accessGranted) { _, _ in reloadDayEvents() }
        .onChange(of: calendar.eventsRevision) { _, _ in reloadDayEvents() }
        .onDisappear { cancelSearch() }
    }

    private var libraryColumn: some View {
        VStack(spacing: 0) {
            weekHeading
            weekStrip
            Divider()
            searchBar
            Divider()
            resultList
        }
    }

    private var weekHeading: some View {
        HStack(spacing: 8) {
            if let first = weekDays.first, let last = weekDays.last {
                Text(Self.weekRangeFormatter.string(from: first, to: last))
                    .font(.caption.weight(.medium))
                    .lineLimit(1)
                    .help(Self.weekRangeFormatter.string(from: first, to: last))
            }
            Spacer(minLength: 0)
            Button(L.t("Сегодня", "Today", "今天")) {
                weekAnchor = Calendar.current.startOfDay(for: Date())
                selectedDay = weekAnchor
            }
            .charoite(.link, .s)
            .help(L.t("Показать записи и события сегодня", "Show today's recordings and events", "显示今天的录音和日程"))
            if selectedDay != nil {
                Button(L.t("Весь архив", "Whole archive", "全部档案")) { selectedDay = nil }
                    .charoite(.link, .s)
            }
        }
        .padding(.horizontal, 10)
        .padding(.top, 8)
        .disabled(searchActive)
        .opacity(searchActive ? 0.4 : 1)
    }

    // MARK: - Полоса недели

    private var searchActive: Bool {
        !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var weekDays: [Date] {
        let cal = Calendar.current
        let start = cal.dateInterval(of: .weekOfYear, for: weekAnchor)?.start ?? weekAnchor
        return (0..<7).compactMap { cal.date(byAdding: .day, value: $0, to: start) }
    }

    private var recordedDays: Set<Date> {
        Set(repository.records.map { Calendar.current.startOfDay(for: $0.startedAt) })
    }

    private var weekStrip: some View {
        HStack(spacing: 3) {
            Button { shiftWeek(-1) } label: { Image(systemName: "chevron.left") }
                .charoite(.icon, .s)
                .help(L.t("Прошлая неделя", "Previous week", "上一周"))
                .accessibilityLabel(Text(L.t("Прошлая неделя", "Previous week", "上一周")))
            ForEach(weekDays, id: \.self) { day in
                dayCell(day)
            }
            Button { shiftWeek(1) } label: { Image(systemName: "chevron.right") }
                .charoite(.icon, .s)
                .help(L.t("Следующая неделя", "Next week", "下一周"))
                .accessibilityLabel(Text(L.t("Следующая неделя", "Next week", "下一周")))
            if calendar.accessGranted != true {
                Button {
                    calendarBriefs = true
                    calendar.enable(askForNotifications: true)
                } label: {
                    Image(systemName: "calendar.badge.plus")
                }
                .charoite(.icon, .s)
                .help(L.t("Подключить календарь: события дня появятся рядом с записями (локально, только чтение)",
                          "Connect the calendar: the day's events appear next to recordings (local, read-only)",
                          "连接日历：当天日程将与录音并排显示（本地，只读）"))
                .accessibilityLabel(Text(L.t("Подключить календарь", "Connect calendar", "连接日历")))
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
        .opacity(searchActive ? 0.4 : 1)
        .disabled(searchActive)
    }

    private func dayCell(_ day: Date) -> some View {
        let cal = Calendar.current
        let isSelected = selectedDay.map { cal.isDate(day, inSameDayAs: $0) } ?? false
        let isToday = cal.isDate(day, inSameDayAs: Date())
        let hasRecords = recordedDays.contains(cal.startOfDay(for: day))
        return Button {
            selectedDay = isSelected ? nil : cal.startOfDay(for: day)
        } label: {
            VStack(spacing: 2) {
                Text(Self.weekdayFormatter.string(from: day))
                    .font(.caption2)
                    .foregroundStyle(isSelected ? Color.white.opacity(0.85) : .secondary)
                Text(Self.dayNumberFormatter.string(from: day))
                    .font(.callout.weight(isToday ? .bold : .regular).monospacedDigit())
                    .foregroundStyle(isSelected ? .white : (isToday ? Theme.accent : .primary))
                Circle()
                    .fill(hasRecords ? (isSelected ? Color.white : Theme.accent) : Color.clear)
                    .frame(width: 4, height: 4)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 4)
            .background(RoundedRectangle(cornerRadius: 7)
                .fill(isSelected ? Theme.accent : Color.clear))
            .contentShape(RoundedRectangle(cornerRadius: 7))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(Text(Self.fullDayFormatter.string(from: day)))
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }

    private func shiftWeek(_ direction: Int) {
        if let day = Calendar.current.date(byAdding: .day, value: direction * 7, to: weekAnchor) {
            weekAnchor = Calendar.current.startOfDay(for: day)
        }
    }

    private func reloadDayEvents() {
        guard let day = selectedDay else {
            dayEvents = []
            return
        }
        dayEvents = calendar.events(on: day)
    }

    // MARK: - Поиск

    private var searchBar: some View {
        HStack(spacing: 8) {
            Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
            TextField(L.t("Тема, участник, решение…",
                          "Topic, participant, decision…",
                          "主题、参会者、决定…"), text: $query)
                .textFieldStyle(.plain)
                .onSubmit { runSearch(debounced: false) }
                .onChange(of: query) { _, value in
                    if value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        cancelSearch()
                        // Встреча, открытая из поиска, — явный выбор: фильтр дня снимается,
                        // неделя переходит к ней, а не она подменяется первой записью дня.
                        alignDayWithExplicitSelection()
                        chooseDefaultIfNeeded()
                    } else {
                        runSearch()
                    }
                }
            if isSearching { ProgressView().controlSize(.small) }
            if !query.isEmpty {
                Button {
                    query = ""
                    cancelSearch()
                } label: { Image(systemName: "xmark.circle.fill") }
                    .buttonStyle(.plain).foregroundStyle(.secondary)
                    .help(L.t("Сбросить поиск", "Clear search", "清除搜索"))
                    .accessibilityLabel(Text(L.t("Сбросить поиск", "Clear search", "清除搜索")))
            }
        }
        .padding(11)
    }

    // MARK: - Лента

    @ViewBuilder
    private var resultList: some View {
        if searchActive {
            searchResults
        } else if let day = selectedDay {
            dayFeed(day)
        } else if repository.records.isEmpty {
            emptyList
        } else {
            archiveFeed
        }
    }

    /// Кнопки в ScrollView, а не List с selection: List в этом окне молча
    /// терял и подсветку, и клики (сайдбар, 04.08), а карточке нужна своя
    /// рамка выбора вместо системной заливки строки. Осознанная плата —
    /// стрелки ↑/↓ по ленте не ходят (Tab по карточкам остаётся); результаты
    /// поиска живут в List, как и раньше, там клики не терялись.
    private var archiveFeed: some View {
        let sections = LibraryScreenPolicy.sections(repository.records, date: \.startedAt)
        return ScrollView {
            LazyVStack(alignment: .leading, spacing: 4) {
                summaryLine
                ForEach(sections, id: \.bucket) { section in
                    sectionHeader(section.bucket.title, count: section.items.count)
                    ForEach(section.items) { record in
                        recordCard(record, bucket: section.bucket)
                    }
                }
            }
            .padding(.horizontal, 8)
            .padding(.bottom, 8)
        }
    }

    /// «8 встреч · 1 собирается · 1 с ошибкой» — у каждого числа источник:
    /// состояние конвейера. Нули не пишем.
    private var summaryLine: some View {
        let s = LibraryScreenPolicy.summary(repository.records.map(\.state))
        return HStack(spacing: 4) {
            Text(LibraryScreenPolicy.meetings(s.total)).foregroundStyle(.secondary)
            if s.processing > 0 {
                Text("·").foregroundStyle(.quaternary)
                Text(L.t("\(s.processing) собирается", "\(s.processing) processing", "\(s.processing) 处理中"))
                    .foregroundStyle(Theme.accent)
            }
            if s.failed > 0 {
                Text("·").foregroundStyle(.quaternary)
                Text(L.t("\(s.failed) с ошибкой", "\(s.failed) failed", "\(s.failed) 失败"))
                    .foregroundStyle(Theme.warning)
            }
        }
        .font(.caption)
        .padding(.horizontal, 4)
        .padding(.top, 8)
    }

    private func sectionHeader(_ title: String, count: Int) -> some View {
        HStack(spacing: 8) {
            Text(title.uppercased())
                .font(.caption2.weight(.semibold))
                .kerning(0.8)
                .foregroundStyle(.secondary)
            Text("\(count)")
                .font(.caption2.weight(.semibold))
                .foregroundStyle(Theme.accent)
                .padding(.horizontal, 6)
                .padding(.vertical, 2)
                .background(Capsule().fill(Theme.accent.opacity(0.10)))
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 4)
        .padding(.top, 8)
        .padding(.bottom, 4)
        .accessibilityElement(children: .combine)
    }

    /// Поиск не может идти, если папка графа не задана или недоступна. Папку
    /// выбирает мастер первого запуска; отсюда config.yaml не пишется, только
    /// показывается.
    private var searchBlocked: (title: String, text: String)? {
        switch searchReadiness {
        case .notConfigured:
            return (L.t("Папка памяти не настроена", "Memory folder not configured", "未设置记忆文件夹"),
                    L.t("Поиск пока недоступен: папка графа не настроена. Укажите graph_dir в config.yaml.",
                        "Search is unavailable because no graph folder is configured. Set graph_dir in config.yaml.",
                        "尚未设置图谱文件夹，搜索暂不可用。请在 config.yaml 中设置 graph_dir。"))
        case .unavailable(let url):
            return (L.t("Папка памяти недоступна", "Memory folder unavailable", "记忆文件夹不可用"),
                    L.t("Не удалось прочитать папку графа \(url.path) или её папки Встречи-архив и Встречи: подключите диск, проверьте права на папки или graph_dir в config.yaml, затем нажмите Enter в поле поиска.",
                        "Could not read the graph folder \(url.path) or its Встречи-архив and Встречи folders: connect the drive, check folder permissions or graph_dir in config.yaml, then press Return in the search field.",
                        "无法读取图谱文件夹 \(url.path) 或其中的 Встречи-архив 和 Встречи 文件夹：请连接磁盘、检查文件夹权限或 config.yaml 中的 graph_dir，然后在搜索框中按回车。"))
        case .ready, nil:
            return nil
        }
    }

    @ViewBuilder
    private var searchResults: some View {
        if let blocked = searchBlocked {
            EmptyState(title: blocked.title, text: blocked.text,
                       systemImage: "folder.badge.questionmark") {
                Button(L.t("Показать config.yaml", "Show config.yaml", "显示 config.yaml")) {
                    // Первый запуск мог не дойти до конфига: тогда — ближайшая
                    // существующая папка, а не пустое окно Finder. Диск — вне
                    // главного потока: корень данных бывает на уснувшем сетевом томе.
                    let root = AppSettings.charoiteRoot
                    Task.detached(priority: .userInitiated) {
                        let target = [root.appendingPathComponent("config/config.yaml"),
                                      root.appendingPathComponent("config"), root]
                            .first { FileManager.default.fileExists(atPath: $0.path) } ?? root
                        await MainActor.run { _ = NSWorkspace.shared.activateFileViewerSelecting([target]) }
                    }
                }
                .charoite(.regular, .s)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        } else if hits.isEmpty {
            if isSearching {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text(L.t("Ищу в материалах встреч…", "Searching meeting materials…", "正在搜索会议资料…"))
                        .font(.callout).foregroundStyle(.secondary)
                }
                .padding(16)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            } else {
                EmptyState(title: L.t("Ничего не найдено", "Nothing found", "未找到结果"),
                           text: L.t("Искал «\(query.trimmingCharacters(in: .whitespacesAndNewlines))» в резюме, минутках, разборах и узлах графа. Попробуйте одно слово или имя участника.",
                                     "Searched “\(query.trimmingCharacters(in: .whitespacesAndNewlines))” in summaries, minutes, analyses and graph nodes. Try a single word or a participant's name.",
                                     "已在摘要、纪要、分析和图谱节点中搜索“\(query.trimmingCharacters(in: .whitespacesAndNewlines))”。试试单个词或参会者姓名。"),
                           systemImage: "magnifyingglass") {
                    Button(L.t("Сбросить поиск", "Clear search", "清除搜索")) {
                        query = ""
                        cancelSearch()
                    }
                    .charoite(.quiet, .s)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        } else {
            List(hits) { hit in
                Button { open(hit) } label: {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(hit.title).font(.callout.weight(.medium)).lineLimit(1)
                        Text(hit.snippet).font(.caption).foregroundStyle(.secondary).lineLimit(3)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .padding(.vertical, 3)
            }
            .listStyle(.sidebar)
        }
    }

    // MARK: - Лента дня

    private func dayRecords(_ day: Date) -> [MeetingRecord] {
        repository.records
            .filter { Calendar.current.isDate($0.startedAt, inSameDayAs: day) }
            .sorted { $0.startedAt < $1.startedAt }
    }

    /// События, к которым не прикрепилась ни одна запись: их показываем
    /// приглушёнными строками. События с записью отдельно не показываем —
    /// запись сама говорит за встречу, дубль только путал бы.
    private func unrecordedEvents(_ day: Date) -> [CalendarService.DayEvent] {
        let board = CalendarDayMatch.board(
            events: dayEvents,
            recordStarts: dayRecords(day).map { ($0.id, $0.startedAt) })
        return board.slots.filter { $0.recordIDs.isEmpty }.map { $0.event }
    }

    @ViewBuilder
    private func dayFeed(_ day: Date) -> some View {
        let records = dayRecords(day)
        let missed = unrecordedEvents(day)
        VStack(spacing: 0) {
            HStack(spacing: 6) {
                Text(Self.fullDayFormatter.string(from: day))
                    .font(.callout.weight(.semibold))
                Text(dayCount(records: records.count, events: missed.count))
                    .font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button {
                    selectedDay = nil
                } label: { Image(systemName: "xmark.circle.fill") }
                    .buttonStyle(.plain).foregroundStyle(.secondary)
                    .help(L.t("Весь архив", "Whole archive", "全部档案"))
                    .accessibilityLabel(Text(L.t("Весь архив", "Whole archive", "全部档案")))
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            Divider()
            switch CalendarDayMatch.emptyState(
                recordCount: records.count,
                eventCount: missed.count,
                calendarConnected: calendar.accessGranted == true
            ) {
            case .calendarUnavailable:
                calendarUnavailableDay
            case .quietDay:
                VStack(spacing: 8) {
                    Image(systemName: "moon.zzz").foregroundStyle(.quaternary)
                    Text(L.t("Тихий день: ни записей, ни событий.",
                             "A quiet day: no recordings, no events.",
                             "安静的一天：没有录音，也没有日程。"))
                        .font(.callout).foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            case .none:
                // Записи и события вперемешку по времени: событие 09:00 стоит
                // выше записи 15:00, как в дне и было (Codex, круг-1).
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 4) {
                        ForEach(dayItems(records: records, events: missed)) { item in
                            switch item {
                            case .record(let record): recordCard(record, bucket: .today)
                            case .event(let event): eventRow(event)
                            }
                        }
                    }
                    .padding(8)
                }
            }
        }
    }

    /// Элемент ленты дня: запись или событие без записи, в одном порядке времени.
    private enum DayItem: Identifiable {
        case record(MeetingRecord)
        case event(CalendarService.DayEvent)

        var id: String {
            switch self {
            case .record(let record): return "record:" + record.id
            case .event(let event): return "event:" + event.id
            }
        }

        var time: Date {
            switch self {
            case .record(let record): return record.startedAt
            case .event(let event): return event.start
            }
        }
    }

    private func dayItems(records: [MeetingRecord], events: [CalendarService.DayEvent]) -> [DayItem] {
        (records.map(DayItem.record) + events.map(DayItem.event)).sorted { $0.time < $1.time }
    }

    private var calendarUnavailableDay: some View {
        VStack(spacing: 8) {
            Image(systemName: "calendar.badge.exclamationmark")
                .foregroundStyle(.quaternary)
            Text(L.t("Записей за этот день нет. События календаря недоступны.",
                     "No recordings for this day. Calendar events are unavailable.",
                     "这一天没有录音，且无法读取日历事件。"))
                .font(.callout)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
            Button(L.t("Подключить календарь", "Connect calendar", "连接日历")) {
                calendarBriefs = true
                calendar.enable(askForNotifications: true)
            }
            .charoite(.prominent)
        }
        .padding()
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func dayCount(records: Int, events: Int) -> String {
        var parts: [String] = []
        if records > 0 {
            parts.append(L.t("записей: \(records)", "\(records) recordings", "录音 \(records)"))
        }
        if events > 0 {
            parts.append(L.t("без записи: \(events)", "\(events) not recorded", "未录音 \(events)"))
        }
        return parts.joined(separator: " · ")
    }

    /// Событие календаря без записи: время и правда о нём — прошло мимо
    /// архива, идёт сейчас или ещё впереди. Не кликается: открывать нечего.
    private func eventRow(_ event: CalendarService.DayEvent) -> some View {
        let now = Date()
        let end = event.end ?? event.start.addingTimeInterval(30 * 60)
        let isLive = event.start <= now && now <= end
        let isFuture = event.start > now
        return HStack(spacing: 7) {
            Text(Self.timeFormatter.string(from: event.start))
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)
            Text(event.title)
                .font(.callout)
                .lineLimit(1)
                .foregroundStyle(.secondary)
            Spacer()
            if isLive {
                Text(L.t("идёт", "now", "进行中"))
                    .font(.caption.weight(.medium))
                    .foregroundStyle(Theme.accent)
            } else if isFuture {
                Text(L.t("впереди", "upcoming", "即将开始"))
                    .font(.caption2).foregroundStyle(.tertiary)
            } else {
                Text(L.t("без записи", "not recorded", "未录音"))
                    .font(.caption2).foregroundStyle(.tertiary)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .opacity(isFuture || isLive ? 1 : 0.62)
    }

    private var emptyList: some View {
        EmptyState(title: L.t("Встреч пока нет", "No meetings yet", "还没有会议"),
                   text: L.t("После первой записи здесь появится история: резюме, минутки, поручения и стенограмма каждой встречи.",
                             "After the first recording the history appears here: summary, minutes, action items and the transcript of every meeting.",
                             "首次录音后，这里会出现历史：每次会议的摘要、纪要、任务与逐字稿。"),
                   systemImage: "rectangle.stack") {
            Button(L.t("Записать первую встречу", "Record the first meeting", "录制第一场会议")) {
                navigation.open(.meeting)
            }
            .charoite(.regular, .s)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private var showsSelectedDetail: Bool {
        LibraryScreenPolicy.showsSelectedDetail(
            searchActive: searchActive, isSearching: isSearching,
            searchBlocked: searchBlocked != nil, selectedID: navigation.selectedMeetingID,
            matchingIDs: hits.compactMap { hit in
                // Узел открывается файлом, а не карточкой встречи (см. open).
                guard hit.kind != .node else { return nil }
                return repository.record(matching: hit)?.id
            })
    }

    @ViewBuilder
    private var detail: some View {
        if !showsSelectedDetail {
            ContentUnavailableView(
                L.t("Результаты поиска", "Search results", "搜索结果"),
                systemImage: "magnifyingglass",
                description: Text(L.t("Выберите встречу в результатах слева. При пустой выдаче измените или сбросьте запрос; состояние поиска показано рядом.",
                                      "Select a meeting from the results on the left. If there are no results, change or clear the query; search status is shown alongside.",
                                      "请从左侧结果中选择会议。若没有结果，请修改或清除查询；搜索状态显示在旁边。")))
        } else if let record = repository.record(id: navigation.selectedMeetingID) {
            if record.state == .ready {
                MeetingCardView(meeting: record.snapshot, embedded: true, preloadedCard: record.card)
                    .id(record.id)
            } else {
                processingDetail(record)
            }
        } else {
            ContentUnavailableView(
                L.t("Выберите встречу", "Select a meeting", "请选择会议"),
                systemImage: "rectangle.stack",
                description: Text(L.t("Слева — записи и поиск по решениям.",
                                      "Recordings and decision search are on the left.",
                                      "左侧可查看录音并搜索决定。")))
        }
    }

    private func processingDetail(_ record: MeetingRecord) -> some View {
        VStack(spacing: 14) {
            Image(systemName: record.state == .error ? "exclamationmark.triangle" : "gearshape.2")
                .font(.largeTitle).foregroundStyle(stateColor(record.state))
            Text(record.title).font(.title3.weight(.semibold))
            Text(stateText(record.snapshot)).foregroundStyle(.secondary)
            HStack {
                Button(L.t("Стенограмма", "Transcript", "逐字稿")) {
                    processing.openTranscript(record.snapshot)
                }
                .charoite()
                if processing.canRetry(record.snapshot) {
                    Button(L.t("Повторить обработку", "Retry processing", "重试处理")) {
                        processing.retry(record.snapshot)
                    }
                    .charoite(.prominent)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func runSearch(debounced: Bool = true) {
        searchTask?.cancel()
        let submitted = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let readiness = LibrarySearchReadiness.resolve(graphDir: AppSettings.graphDir)
        guard !submitted.isEmpty, case .ready(let graph) = readiness else {
            searchReadiness = submitted.isEmpty ? nil : readiness
            cancelSearch()
            return
        }
        searchReadiness = readiness
        hits = []
        isSearching = true
        searchTask = Task { @MainActor in
            if debounced {
                do { try await Task.sleep(nanoseconds: 350_000_000) } catch { return }
            }
            // окно библиотеки ищет и по узлам графа: запрос «имя человека»
            // ведёт к его узлу со всей историей, а не только к встречам
            let found = await MeetingSearch.searchLibraryAsync(submitted, graph: graph,
                                                               includeNodes: true)
            guard !Task.isCancelled,
                  submitted == query.trimmingCharacters(in: .whitespacesAndNewlines) else { return }
            hits = found ?? []
            searchReadiness = found == nil ? .unavailable(graph) : .ready(graph)
            isSearching = false
        }
    }

    private func cancelSearch() {
        searchTask?.cancel()
        searchTask = nil
        hits = []
        isSearching = false
    }

    private func open(_ hit: MeetingSearch.Hit) {
        // узел графа не встреча: пустой day не должен даже теоретически
        // сматчить карточку записи (ревью 15.08) — сразу файлом
        if hit.kind == .node {
            NSWorkspace.shared.open(hit.file)
            return
        }
        if let record = repository.record(matching: hit) {
            navigation.selectedMeetingID = record.id
        } else {
            NSWorkspace.shared.open(hit.file)
        }
    }

    /// Opening a meeting from another screen takes precedence over a saved day filter.
    private func alignDayWithExplicitSelection() {
        guard let day = selectedDay,
              let record = repository.record(id: navigation.selectedMeetingID),
              !Calendar.current.isDate(record.startedAt, inSameDayAs: day) else { return }
        selectedDay = nil
        weekAnchor = Calendar.current.startOfDay(for: record.startedAt)
    }

    private func chooseDefaultIfNeeded() {
        navigation.selectedMeetingID = LibraryScreenPolicy.selectedID(
            in: repository.records, current: navigation.selectedMeetingID, day: searchActive ? nil : selectedDay,
            id: { $0.id }, date: { $0.startedAt })
    }

    func stateColor(_ state: MeetingProcessingSnapshot.State) -> Color {
        switch state {
        case .ready: return Theme.ok
        case .processing: return Theme.accent
        case .error: return Theme.warning
        case .empty, .unknown: return .secondary
        }
    }

    func stateText(_ snapshot: MeetingProcessingSnapshot) -> String {
        switch MeetingProcessingPolicy.resolvedState(snapshot) {
        case .ready: return MeetingProcessingPolicy.readyText(for: snapshot)
        case .processing: return L.t("Обрабатывается…", "Processing…", "处理中…")
        case .error: return L.t("Ошибка — исходник сохранён", "Failed — source kept", "失败——原始文件已保留")
        case .empty: return L.t("В записи нет речи", "No speech in the recording", "录音中没有语音")
        case .unknown: return L.t("Неизвестное состояние", "Unknown state", "未知状态")
        }
    }

    // MARK: - Форматтеры

    static let timeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = L.locale
        f.dateFormat = "HH:mm"
        return f
    }()

    private static let weekRangeFormatter: DateIntervalFormatter = {
        let f = DateIntervalFormatter()
        f.locale = L.locale
        f.dateTemplate = "dMMMy"
        return f
    }()

    private static let weekdayFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = L.locale
        f.setLocalizedDateFormatFromTemplate("EE")
        return f
    }()

    private static let dayNumberFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = .current
        f.dateFormat = "d"
        return f
    }()

    private static let fullDayFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = L.locale
        f.setLocalizedDateFormatFromTemplate("EEEE d MMMM")
        return f
    }()
}

#endif
