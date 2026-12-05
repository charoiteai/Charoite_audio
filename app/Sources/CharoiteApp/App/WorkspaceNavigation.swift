import SwiftUI

#if os(macOS)

enum WorkspaceSection: String, CaseIterable, Identifiable {
    case today
    case meeting
    case meetings
    case inbox
    case tasks
    case memory

    var id: String { rawValue }

    var title: String {
        switch self {
        case .today: return L.t("Сегодня", "Today", "今天")
        case .meeting: return L.t("Встреча", "Meeting", "会议")
        case .meetings: return L.t("Встречи", "Meetings", "会议记录")
        case .inbox: return L.t("Внешняя запись", "External recording", "外部录音")
        case .tasks: return L.t("Задачи", "Tasks", "任务")
        case .memory: return L.t("Память", "Memory", "记忆")
        }
    }

    var icon: String {
        switch self {
        case .today: return "sun.max"
        case .meeting: return "waveform"
        case .meetings: return "rectangle.stack"
        case .inbox: return "tray.and.arrow.down"
        case .tasks: return "checklist"
        case .memory: return "brain.head.profile"
        }
    }
}

/// Одна точка переходов между разделами рабочего стола.
///
/// Меню-бар, карточка встречи и экран подготовки больше не открывают пять
/// независимых окон. Они выбирают раздел здесь и поднимают одно главное окно.
@MainActor
final class WorkspaceNavigation: ObservableObject {
    static let shared = WorkspaceNavigation()

    @Published var selection: WorkspaceSection? = .today
    @Published var selectedMeetingID: String?
    /// Сигнал внешнего открытия встречи (Spotlight / charoite://): библиотека
    /// сбрасывает активный поиск и выравнивает день даже если ID уже был выбран.
    @Published var externalOpenNonce = 0
    /// Фильтр, с которым карточка встречи открывает раздел поручений.
    @Published var selectedTaskMeetingID: String?
    @Published var showFirstRun = false

    private init() {}

    func openFirstRun() {
        showFirstRun = true
        AppDelegate.showMainWindow()
    }

    func openMeetingExternally(id: String) {
        selectedMeetingID = id
        externalOpenNonce &+= 1
        open(.meetings, meetingID: id)
    }

    /// Единая точка старта записи из UI: до завершения первого запуска
    /// открывает мастер, а после — переводит на «Встречу» и запускает запись.
    @discardableResult
    func startRecordingFromUI(firstRunSeen: Bool, start: () -> Void) -> Bool {
        guard firstRunSeen else {
            openFirstRun()
            return false
        }
        open(.meeting)
        start()
        return true
    }

    func open(_ section: WorkspaceSection, meetingID: String? = nil) {
        if let meetingID { selectedMeetingID = meetingID }
        // Общий вход в «Задачи» (кнопка «Задачи · N» на «Встрече», меню) —
        // вся выборка: число на кнопке посчитано по ней, а фильтр встречи,
        // оставшийся от карточки, показал бы другое (№757, круг in1).
        // Фильтр ставит только `openTasks(meetingID:)`.
        if section == .tasks { selectedTaskMeetingID = nil }
        selection = section
        AppDelegate.showMainWindow()
    }

    func openTasks(meetingID: String? = nil) {
        selectedTaskMeetingID = meetingID
        selection = .tasks
        AppDelegate.showMainWindow()
    }
}

#endif
