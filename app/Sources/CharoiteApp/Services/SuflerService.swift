import AVFoundation
import Foundation
#if os(macOS)
import AppKit
/// Мост к локальному суфлёру (папка установки Charoite_audio): запускает
/// python-демон, читает NDJSON-события из stdout, шлёт команды в stdin.
/// Всё локально: аудио → STT → Ollama, ничего не покидает машину.
@MainActor
final class SuflerService: ObservableObject {
    // один сервис на приложение: чат смотрит isRunning, чтобы не вставать
    // в очередь Ollama за встречными генерациями большой модели
    static let shared = SuflerService()
    struct TranscriptLine: Identifiable, Equatable {
        let id = UUID()
        let ts: String
        var speaker: String = ""
        var text: String
    }
    @Published private(set) var isRunning = false
    @Published private(set) var lifecycle: RecordingLifecycle = .idle
    var isTransitioning: Bool { lifecycle.isTransitioning }
    var hasActiveLifecycle: Bool {
        RecordingLifecyclePolicy.isActive(lifecycle, daemonAlive: process?.isRunning == true)
    }
    /// Когда началась текущая запись. Не nil ровно тогда, когда идёт встреча.
    ///
    /// «Идёт запись» без времени — обещание без доказательства: человек,
    /// который вернулся к ноутбуку через час, не может отличить работающую
    /// запись от зависшего индикатора. Часы отсчитывают от старта демона,
    /// а не от первой реплики: тишина в начале встречи тоже записана.
    @Published private(set) var recordingStartedAt: Date?
    @Published var status = L.t("Готов к запуску", "Ready", "就绪")
    /// Текущий статус — про сбой, а не про обычный ход дела.
    ///
    /// Раньше это определялось поиском подстрок в самом статусе («прервалась»,
    /// «Не удалось»), а статусы локализованы: у англо- и китаеязычного
    /// пользователя сообщение об оборванной записи выводилось мелким серым
    /// текстом в одну строку и обрезалось. Признак должен приходить из
    /// модели, а не угадываться по переводу.
    @Published var statusIsError = false
    /// Ошибка от самого демона (`status` c `error: true`), не Swift-`fail()`:
    /// только ей позволено заменять критикал на экране (круг-2 DS, I1).
    @Published var statusErrorFromDaemon = false   // setter внутренний: пишет SuflerService+Status
    /// Липкие предупреждения про всю встречу — слоями по владельцу (№310):
    /// `channel_loss` демона, `capture` захвата, `notifications`; справки демона
    /// `retention` и `power` (№783), проблемы `disk`, `memory`. Один `String?`
    /// на троих давал отбой демона поверх чужого слоя. Приоритет, серьёзность и
    /// чтение — в `SuflerService+Sticky.swift`; старт чистит все слои.
    @Published private(set) var stickyLayers: [String: String] = [:]
    /// Поставить или снять липкий слой. Снятие адресуется теме: кто поставил,
    /// тот и снимает (№232 для канала, №310 для остальных).
    func setSticky(_ topic: String, _ text: String?) {
        if let text { stickyLayers[topic] = text } else { stickyLayers.removeValue(forKey: topic) }
    }
    /// Структурное здоровье живого конвейера. Обычные `status`-события его
    /// не сбрасывают: сообщение про обновлённые минутки не имеет права скрыть
    /// отказ записи на диск или продолжающееся отставание STT.
    @Published private(set) var pipelineHealth = PipelineHealthMonitor()

    /// Ставит статус и помечает его как сообщение об отказе.
    @Published var lines: [TranscriptLine] = []
    /// Тень ленты (№153): мутации — ТОЛЬКО из consume и сбросов start(),
    /// мимо коалессера (SuflerTranscriptFeed.swift, там история) — шторм
    /// или рассинхрон с экраном. Dirty вместо сравнения массивов: диф
    /// 500×2500 символов на каждый флаш грузил тот же main thread (GLM).
    var _linesShadow: [TranscriptLine] = []
    var _linesFlushScheduled = false
    var _linesDirty = false
    @Published var hint = ""

    /// Нить встречи: то, что читают, пока разговор идёт.
    ///
    /// Приходит целиком при каждом изменении — демон дописывает её у себя и
    /// присылает готовый вид. Это не лента: старое не уезжает вверх, а стоит
    /// на месте, и глазу не приходится каждый раз искать, что изменилось.
    @Published var thread = ""
    /// nil is the legacy protocol; an empty array is an authoritative empty thread.
    @Published private(set) var feedBlocks: [TypedFeedBlock]?
    @Published private(set) var feedProtocolFailed = false
    var hintManualID: String?
    var pendingManualQuestions = 0
    var ignoredManualIDs: Set<String> = []
    @Published var liveFeed = false
    @Published var manualRequestEpoch = UUID()
    @Published var isHinting = false
    /// Идёт явный поиск прошлого контекста по кнопке ⏮.
    /// Отдельно от isHinting: подсказка и архив могут выполняться параллельно,
    /// но два архивных разбора одной темы одновременно не нужны.
    // Полей cloud/isClouding больше нет: с #232 облачный ответ идёт в НИТЬ
    // (пакет владельца 24.08), демон событий cloud/cloud_start не эмитит —
    // лента была вечно пустой, guard по isClouding мёртв (три головы по
    // #394, №53). Карточка в SuflerView осталась статичным информером.

    // Живые тумблеры контуров. Выбор запоминается и становится дефолтом
    // следующих встреч (UserDefaults) — «один раз отказался, и так дальше».
    @Published var hintsOn = UserDefaults.standard.object(forKey: "sufler.hints") as? Bool ?? true {
        didSet { applyToggle("hints", hintsOn) }
    }
    // Облако — единственный тумблер, который отправляет стенограмму с машины,
    // поэтому его дефолт «выключено», а не «включено», как у локальных
    // контуров: PRIVACY.md обещает opt-in, и первое включение делает человек.
    // Уже сделанный выбор из UserDefaults уважается как есть.
    @Published var cloudOn = UserDefaults.standard.object(forKey: "sufler.cloud") as? Bool ?? false {
        didSet { applyToggle("cloud", cloudOn) }
    }

    private func applyToggle(_ key: String, _ on: Bool) {
        UserDefaults.standard.set(on, forKey: "sufler.\(key)")
        send("set \(key) \(on ? "on" : "off")")
    }

    /// Часы записи. Секундного таймера здесь больше нет: цифры рисует
    /// `RecordingClock` (TimelineView) от даты старта, поэтому каждую
    /// секунду перерисовываются только они. Секундный @Published
    /// перерисовывал целиком TodayWorkspaceView с десятью ObservedObject
    /// всю встречу — главное слагаемое 37% CPU за 4,5 дня аптайма (№50).
    /// Длительность считается от даты старта, а не накоплением тиков,
    /// поэтому уснувший ноутбук её не «съедает».

    private func startClock() {
        recordingStartedAt = Date()
    }

    func stopClock() {
        recordingStartedAt = nil
    }

    /// Формат живёт в DesignKit рядом с RecordingClock (круг-1 DS, M3:
    /// дизайн-слой не должен тянуть сервис записи ради формата строки);
    /// делегат оставлен, чтобы не трогать существующие вызовы и тесты.
    nonisolated static func clockText(_ seconds: TimeInterval) -> String {
        RecordingClock.text(seconds)
    }

    /// Слишком короткая запись — скорее всего промах по кнопке.
    nonisolated static let tooShortToStop: TimeInterval = 20

    var process: Process?
    /// Концы труб текущего демона (stdin, stdout, daemon.err.log) — у
    /// запуска, а не у сервиса: опоздавший исход старого демона закрывает
    /// свои, не трубы преемника (№619).
    private var launch: DaemonLaunch?
    /// Захват ScreenCaptureKit — основной путь к системному звуку с 07.08.
    /// Живёт столько же, сколько демон: поднимается перед стартом, гаснет
    /// в stop() и при смерти демона.
    var systemAudioCapture: Any?
    private var stdoutBuffer = Data()
    var _hintBuf = ""            // буфер троттла подсказки (см. consume)
    // Панель различает содержимое подсказки: авто-контент (бриф, автоподсказки
    // раз в 75с) нить вправе вытеснить, а ответ на РУЧНОЙ вопрос/подсказку —
    // нет: демон эмитит thread сразу после отпускания hint_lock, то есть через
    // секунды после hint_done ручного ответа (ревью 16.08, №22). Ручной ответ
    // живёт до крестика или до следующей авто-подсказки — та вытесняет.
    var hintIsManual = false
    // Живой НЕзапрошенный стрим (авто-цикл демона): isHinting его не видит
    // (тот взводится только ручными запросами), а thread-событие посреди
    // авто-стрима резало буфер пополам — хвост рисовался с середины фразы.
    @Published private(set) var isAutoHinting = false
    /// Финал последнего авто-стрима (uptime, не настенные часы — NTP-шаг не
    /// должен молодить/убивать карточку; правило файла, третий случай).
    private var _hintDoneUptime: TimeInterval = -1
    var _lastHintUI = Date.distantPast
    // Три независимых пульса: daemon main-thread, сам STT consumer и входные
    // аудиокадры. Раньше первый продолжал слать hb при мёртвом STT, поэтому
    // приложение двадцать минут считало замершую стенограмму здоровой.
    private var lastEventAt = Date()
    private var lastSTTProgressAt: Date?
    private var lastAudioInputAt: Date?
    // Пара часов прошлого тика watchdog: по расхождению стенных и uptime
    // (во сне стоит, как time.monotonic демона) отличаем «проспали» от
    // «зависли» — см. PipelineWatchdog.sleptBetweenTicks.
    private var lastTickWall = Date()
    private var lastTickUptime = ProcessInfo.processInfo.systemUptime
    // Первый stt_progress после сна несёт стенной input_age ≈ длительности
    // сна и надул бы только что перевзведённый якорь обратно (круг 3, GLM).
    private var discardNextInputAge = false
    var watchdog: Timer?
    var userStopped = false
    /// Причина последнего автостопа («silence» | «limit»), пока встреча на экране.
    @Published private(set) var autostopReason: String?
    private var restartAttempts = 0      // защита от краш-лупа: максимум 3 подряд
    /// Причина, которую демон назвал сам перед смертью (`reason` в статусе).
    /// Детерминированный отказ — «корень данных не назван» — повтором не
    /// лечится: три попытки только затрут рецепт, который демон уже прислал
    /// (круг 2 по коду №332, DS C1).
    private var daemonFatalReason: String?

    /// Потери захвата за одну встречу — отдельный потолок: restartAttempts
    /// обнуляется первой же строкой стенограммы, и цикл «потеря → рестарт →
    /// резервный микрофон → снова потеря» был бы бесконечным (Codex, круг-2
    /// по PR #383). Сбрасывается только ручным стартом.
    var captureLossCount = 0
    static let captureLossLimit = 2
    /// Бюджет потерь исчерпан: встреча закрыта, автоперезапуску здесь не место.
    var captureLossExhausted = false
    /// Причина ближайшего перезапуска из-за потери захвата — чтобы
    /// daemonDied не затирал её общим «Запись прервалась».
    var captureLossReason: String?
    /// Текст сбоя, который обязан пережить остановку с `.preserveFailure`:
    /// демон по пути остановки шлёт свои статусы и затирает его.
    var preservedFailure: String?
    /// Подсказка об отказе в уведомлениях показана в этой встрече (SuflerService+Status).
    var notificationsDeniedShown = false
    private var lifecycleGate = RecordingLifecycleGate()

    // Gate остаётся закрытым, а подсистема остановки (соседний файл) ходит к
    // нему через эти обёртки. Иначе поле пришлось бы открыть модулю целиком —
    // и любой код смог бы ПЕРЕУСТАНОВИТЬ его (`gate = RecordingLifecycleGate()`),
    // то есть сбросить идущую остановку в idle мимо всех проверок. Struct
    // с mutating-методами закрыть через `private(set)` нельзя: мутация — это
    // запись (ревью 19.08, пятый круг, DeepSeek).
    var stopToken: UUID? { lifecycleGate.token }
    func gateOwns(_ token: UUID, in phase: RecordingLifecycle) -> Bool {
        lifecycleGate.owns(token, in: phase)
    }
    func gateBeginStop() -> UUID? { lifecycleGate.beginStop() }
    func gateFinishStop(_ token: UUID, daemonAlive: Bool) -> Bool {
        lifecycleGate.finishStop(token, daemonAlive: daemonAlive)
    }
    var captureStartTask: Task<Void, Never>?
    var stopFallbackTask: Task<Void, Never>?
    var captureShutdownToken: UUID?
    /// Фаза остановки — подмашина из ShutdownMachine.swift. Раньше здесь был
    /// счётчик ожиданий, а остальное состояние жило в соседних полях и
    /// согласовывалось прозой; теперь переходы проверяются тестами без UI.
    var shutdownPhase: ShutdownPhase = .idle

    enum CleanupDisposition {
        case stopped
        case preserveFailure
        case restart
    }
    var cleanupDisposition: CleanupDisposition = .stopped

    private var suflerRoot: URL { AppSettings.charoiteRoot }

    /// Пока идёт запись, мак не должен уходить в сон по бездействию: человек
    /// на встрече слушает и не трогает клавиатуру — для системы это «простой»,
    /// и после таймаута она усыпляла машину вместе с записью. Симптом ровно
    /// как 20.07: демон жив, PortAudio-стрим молчит. Дисплею гаснуть можно —
    /// звуку экран не нужен; от закрытой крышки это тоже не спасает, и не
    /// должно: закрыл ноутбук — закончил встречу.
    private var sleepGuard: NSObjectProtocol?

    /// Виден ли страж сна — только чтение, для тестов исхода «сдаёмся»:
    /// провалившаяся запись без снятия стража навсегда запрещала бы маку
    /// спать, и эта правка проходила зелёной (круг 5 по коду №332, DS I2).
    var sleepGuardActive: Bool { sleepGuard != nil }

    func beginSleepGuard() {
        guard sleepGuard == nil else { return }
        sleepGuard = ProcessInfo.processInfo.beginActivity(
            options: [.idleSystemSleepDisabled, .userInitiated],
            reason: L.t("Идёт запись встречи", "Meeting recording in progress", "会议录音进行中"))
    }

    func endSleepGuard() {
        if let guardToken = sleepGuard {
            ProcessInfo.processInfo.endActivity(guardToken)
            sleepGuard = nil
        }
    }

    /// Микрофон открывает не приложение, а дочерний python (PortAudio), поэтому
    /// отказ TCC приходил не ошибкой, а тишиной: демон стартовал, статус писал
    /// «Слушаю», индикатор пульсировал, heartbeat шёл — и через час человек
    /// получал пустую стенограмму. Единственный след — трейсбек в логе, куда
    /// никто не смотрит. Спрашиваем до запуска и говорим прямо.
    private func ensureMicrophone(_ then: @escaping (Bool) -> Void) {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            then(true)
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .audio) { granted in
                DispatchQueue.main.async {
                    then(granted)
                }
            }
        default:
            then(false)
        }
    }

    private func micDenied() {
        fail(L.t("Нет доступа к микрофону — Системные настройки › Конфиденциальность › Микрофон",
                 "No microphone access — System Settings › Privacy › Microphone",
                 "无法访问麦克风 — 系统设置 › 隐私与安全性 › 麦克风"))
        if let url = URL(string:
            "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone") {
            NSWorkspace.shared.open(url)
        }
    }

    func publishLifecycle() {
        lifecycle = lifecycleGate.state
        isRunning = lifecycle == .recording
        flushLines()   // смена фазы не ждёт 250-мс коалессер: хвост ленты
                       // виден сразу на «Стоп»/старте (№153)
    }

    func start(preserveUI: Bool = false) {
        // Состояние меняется синхронно до первого permission/await. Поэтому
        // второй клик, URL command или notification не создаст второй capture.
        guard let token = lifecycleGate.beginStart() else { return }
        publishLifecycle()
        // Микрофон закрывается сразу. До захвата ждём также завершения
        // голосового процесса и озвучки, в том числе от уже закрытой панели.
        VoiceModeService.shared.stopImmediately(reason: .meetingStarted)
        userStopped = false
        autostopReason = nil
        pipelineHealth = PipelineHealthMonitor()
        // Автостоп извещает баннером того, кого нет у экрана. Разрешение
        // раньше запрашивал только календарь — у всех остальных единственный
        // канал оповещения молча не существовал (ревью 18.08 ×2).
        MeetingNotificationService.shared.requestAuthorization { [weak self] in
            self?.noteNotificationsDenied()
        }
        status = L.t("Запускаю…", "Starting…", "启动中…")
        clearErrorFlags()
        stickyLayers = [:]          // новая встреча — прошлые предупреждения не её, все слои
        notificationsDeniedShown = false   // липкий слот чистится каждую встречу — и подсказка о нём тоже (критика GLM по #564)

        // Статус TCC проверяем на каждый Start. Кэшировать сам факт проверки
        // нельзя: после отказа второе нажатие раньше запускало демон в тишине.
        ensureMicrophone { [weak self] granted in
            guard let self, self.lifecycleGate.owns(token, in: .starting) else { return }
            guard granted else {
                self.micDenied()
                self.beginFailedStartCleanup(token: token)
                return
            }
            VoiceOutputBarrier.shared.whenSilent { [weak self] silent in
                guard let self, self.lifecycleGate.owns(token, in: .starting) else { return }
                guard silent else {
                    self.fail(L.t("Озвучка ещё завершается. Повторите запуск записи",
                                  "Speech is still stopping. Try starting the recording again",
                                  "语音播放正在停止，请重试开始录音"))
                    self.beginFailedStartCleanup(token: token)
                    return
                }
                self.continueStart(token: token, preserveUI: preserveUI)
            }
        }
    }

    /// Двухшаговый стоп короткой записи. Константа tooShortToStop годами
    /// описывала защиту от промаха по кнопке, но нигде не применялась
    /// (ревью 15.08 ×2): случайный клик в первые секунды молча убивал
    /// запись. Первый «Стоп» на короткой записи взводит подтверждение и
    /// говорит об этом строкой статуса; второй в течение пяти секунд —
    /// останавливает. Программный stop() защиту не проходит — она про
    /// кнопки, не про автоматизацию.
    private var stopArmedAt: Date?
    /// Взведение видно экранам, а не только строке статуса суфлёра: человек,
    /// нажавший «Стоп» на «Сегодня», должен увидеть подтверждение там же
    /// (ревью 15.08 ×4).
    @Published private(set) var stopConfirmPending = false

    func toggle() {
        switch lifecycle {
        case .idle:
            stopArmedAt = nil
            stopConfirmPending = false
            start()
        case .recording:
            let elapsed = recordingStartedAt.map { Date().timeIntervalSince($0) } ?? 0
            if elapsed < Self.tooShortToStop {
                let armed = stopArmedAt.map { Date().timeIntervalSince($0) <= 5 } ?? false
                if !armed {
                    stopArmedAt = Date()
                    stopConfirmPending = true
                    status = L.t("Запись только началась — «Стоп» ещё раз, чтобы точно остановить",
                                 "Recording just started — press Stop again to confirm",
                                 "录音刚开始——再按一次停止以确认")
                    Task { [weak self] in   // взведение гаснет само через 5 с
                        try? await Task.sleep(nanoseconds: 5_200_000_000)
                        await MainActor.run { [weak self] in
                            guard let self, let at = self.stopArmedAt,
                                  Date().timeIntervalSince(at) > 5 else { return }
                            self.stopConfirmPending = false
                        }
                    }
                    return
                }
            }
            stopArmedAt = nil
            stopConfirmPending = false
            stop()
        case .starting, .stopping:
            break
        }
    }

    private func continueStart(token: UUID, preserveUI: Bool) {
        guard lifecycleGate.owns(token, in: .starting) else { return }
        // При корректной state machine idle никогда не сосуществует с живым
        // дочерним процессом. Guard оставляем как fail-closed страховку после
        // обновления со старой версии или будущей регрессии.
        guard process?.isRunning != true else {
            fail(L.t("Предыдущая встреча ещё завершается — попробуйте снова через несколько секунд",
                     "The previous meeting is still finishing — try again in a few seconds",
                     "上一场会议仍在收尾——请几秒后重试"))
            beginFailedStartCleanup(token: token)
            return
        }
        if !preserveUI {                 // авто-рестарт не должен стирать встречу с экрана
            lines = []; _linesShadow = []
            hint = ""; _hintDoneUptime = -1
            // Нить прошлой встречи держится на экране до старта следующей —
            // после «Стоп» её дочитывают и копируют. Но в новую встречу она
            // ехать не должна: демон пришлёт нить не сразу, и первые минуты
            // человек читал бы вчерашний разговор как сегодняшний.
            thread = ""
            feedBlocks = nil; feedProtocolFailed = false; resetManualCorrelation()
            liveFeed = false
            // Ручной старт — это новая попытка, а не продолжение краш-лупа.
            // Без сброса одна неудачная серия (например, осиротевший python
            // держал flock) навсегда выключала автовосстановление: человек жал
            // «Слушать встречу» и мгновенно получал то же ⛔️ без объяснения.
            restartAttempts = 0
            captureLossCount = 0
            captureLossReason = nil
            captureLossExhausted = false
            preservedFailure = nil
        }
        _hintBuf = ""; _lastHintUI = .distantPast
        hintIsManual = false
        resetManualCorrelation()
        // демон мог умереть посреди генерации — hint_done уже не придёт,
        // без сброса кнопки Подсказка/Claude/Протокол залипали заблокированными
        isHinting = false
        isAutoHinting = false

        // Системный звук берём ScreenCaptureKit: агрегатных устройств он не
        // создаёт, поэтому подвесить CoreAudio не может — в отличие от тапов,
        // стоивших четырёх подвесов 06–07.08. Захват поднимаем ДО демона:
        // манифест обязан существовать к моменту, когда python выбирает
        // источники, иначе встреча уйдёт на BlackHole.
        if #available(macOS 13.0, *), systemAudioCapture == nil {
            SystemAudioCapture.captureLog("старт записи: поднимаю ScreenCaptureKit")
            let capture = SystemAudioCapture()
            // Поток ScreenCaptureKit умер посреди встречи и не пересоздался
            // (карточка №35): человек должен узнать сразу, а не из пустой
            // стенограммы — на macOS 15 с ним уходит и микрофон.
            capture.onCaptureLost = { [weak self] reason, userStopped in
                self?.captureLost(reason: reason, userStopped: userStopped)
            }
            capture.onCaptureRecovered = { [weak self] _ in self?.captureRecovered() }
            systemAudioCapture = capture
            let task = Task { @MainActor [weak self] in
                let ready = await capture.start()
                guard let self else {
                    await capture.stop()
                    return
                }
                self.captureStartTask = nil
                // Stop мог прийти, пока ScreenCaptureKit ждал первые кадры.
                // Устаревший completion не имеет права запускать daemon.
                guard self.lifecycleGate.owns(token, in: .starting) else { return }
                if !ready {
                    self.systemAudioCapture = nil
                    self.announceCaptureFallback()   // фолбэк — вслух, не молча на BlackHole (№140)
                } else if capture.micFallback != .none {
                    // микрофон в поток не попал — демон пишет его отдельно (аудит 13.09, DS I1)
                    // а предупреждение — на всю встречу (DS I2 по #564)
                    self.setSticky(StickyTopic.capture, Self.micFallbackText(capture.micFallback))
                }
                SystemAudioCapture.captureLog(ready ? "захват готов — демон стартует с манифестом" : "захват НЕ поднялся — демон уйдёт на BlackHole")
                self.launchDaemon(preserveUI: preserveUI, token: token)
            }
            captureStartTask = task
            return
        }
        // Блок старта пропущен: capture остался от прошлой встречи — главный
        // подозреваемый тихого фолбэка №140; мёртвый остаток = встреча без
        // манифеста, говорим вслух, как в ветке !ready (GLM M8). Гейт по
        // captureStartTask: «ещё поднимается» ≠ «не поднялся» (DS r2 M5).
        let leftoverActive = (systemAudioCapture as? SystemAudioCapture)?.isActive ?? false
        SystemAudioCapture.captureLog("старт записи БЕЗ нового захвата: " + (leftoverActive ? "живой остаток прошлой встречи — переиспользуем" : "мёртвый остаток — встреча уйдёт на BlackHole"))
        if !leftoverActive, captureStartTask == nil { announceCaptureFallback() }
        launchDaemon(preserveUI: preserveUI, token: token)
    }

    /// Запуск python-демона. Отделён от start(), потому что захват звука
    /// поднимается асинхронно, а демон обязан стартовать ПОСЛЕ него.
    private func launchDaemon(preserveUI: Bool, token: UUID) {
        guard lifecycleGate.owns(token, in: .starting) else { return }
        let p = Process()
        // Код — из бандла (если он там), данные — в рабочую папку человека:
        // бандл подписан и доступен только на чтение. Обещание держится
        // кодом с 16.08: `codeRoot` больше не подхватывает записываемую
        // копию молча — иначе процесс без прав на микрофон подкладывал бы
        // свой daemon.py и исполнялся с нашими (см. AppSettings.codeRoot).
        p.arguments = ["src/daemon.py"]
        AppSettings.preparePython(p, root: suflerRoot)

        let l = DaemonLaunch.prepare(p, logDir: suflerRoot.appendingPathComponent("logs"))
        LogTrim.trim(SystemAudioCapture.captureLogURL)   // журнал захвата — тот же потолок, что у daemon.err.log (DS M2)
        beginLaunch(l, wire: true)

        do {
            try p.run()
            process = p
            launch = l
            guard lifecycleGate.markRecording(token) else {
                p.terminate()
                return
            }
            publishLifecycle()
            beginSleepGuard()
            startClock()
            // Сохранённые дефолты — новому демону (stdin буферизуется до
            // готовности). Метка quiet: это синхронизация, не живой клик —
            // без неё каждый авто-рестарт демона рождал «⚙️ … выключены» и
            // затирал строку «Запись прервалась — восстанавливаю» (круги
            // 1-2 по #394). Статус остаётся только у переключений человеком.
            for (key, on) in [("hints", hintsOn), ("cloud", cloudOn)] where !on {
                send("set \(key) off quiet")
            }
            // Тезисный контур убран целиком (пакет владельца 24.08, свойство
            // thesesOn удалено партией G-П1 карты #402): включить слой некому
            // — глушим безусловно; посылка НЕСУЩАЯ, демон иначе поднимет
            // слой дефолтом.
            send("set theses off quiet")
            lastEventAt = Date()
            lastSTTProgressAt = nil
            lastAudioInputAt = nil
            pipelineHealth = PipelineHealthMonitor()
            lastTickWall = Date()
            lastTickUptime = ProcessInfo.processInfo.systemUptime
            watchdog?.invalidate()
            watchdog = Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { [weak self] _ in
                Task { @MainActor [weak self] in self?.checkAlive() }
            }
        } catch {
            l.close()
            fail(L.t("Не удалось начать запись: \(error.localizedDescription)", "Could not start recording: \(error.localizedDescription)", "无法开始录音：\(error.localizedDescription)"))
            beginFailedStartCleanup(token: token)
        }
    }

    /// До `run()`: хвост строки и причина отказа принадлежат прошлому демону.
    /// Смерть запуска приходит после EOF его stdout (`DaemonLaunch`, №619).
    private func beginLaunch(_ l: DaemonLaunch, wire: Bool) {
        launch?.close()
        launch = nil
        stdoutBuffer = Data()
        daemonFatalReason = nil
        resetManualCorrelation()
        // Прежний запуск закрыт выше, а закрытый молчит: события идут только от текущего.
        l.attach(onOutput: { [weak self] in self?.consume($0) },
                 onDead: { [weak self] l in self?.launch = nil; self?.daemonDied(l.process) })
        if wire { l.wireHandles() }
    }

    /// Демон-процесс умер (крэш или наш terminate). Если это не ручной Стоп —
    /// поднимаем свежий, не стирая встречу с экрана (стенограмма-файл цел).
    /// Зовётся только после того, как stdout запуска дочитан: иначе строка
    /// с причиной отказа приходила после решения о повторе.
    private func daemonDied(_ proc: Process) {
        guard proc === process else { return }  // умер прошлый демон, не текущий
        process = nil
        let wasRecording = lifecycle == .recording
        stopClock()
        isHinting = false   // ждать hint_done от мёртвого демона бессмысленно
        resetManualCorrelation()
        disarmHintTimeout()
        watchdog?.invalidate()
        watchdog = nil
        lastSTTProgressAt = nil
        lastAudioInputAt = nil
        pipelineHealth = PipelineHealthMonitor()

        // Штатный Stop уже перевёл gate в stopping. Только теперь, после
        // фактической смерти читателя, можно закрывать capture и разрешать
        // следующую встречу.
        if lifecycle == .stopping, let token = lifecycleGate.token {
            // Через машину: `daemonExited` было объявлено и оттестировано,
            // но сервис его не слал — ровно тот же класс дефекта, что с
            // `killTimeout` кругом раньше (ревью 19.08).
            applyShutdown(.daemonExited, token: token)
            return
        }

        // Статусы читает человек на встрече, а не разработчик в логах. «Демон
        // умер», «нет heartbeat» ему ничего не говорят — важно другое: пишется
        // ли встреча прямо сейчас и надо ли что-то делать руками.
        let решение = Self.restartDecision(wasRecording: wasRecording,
                                           userStopped: userStopped,
                                           attempts: restartAttempts,
                                           daemonReason: daemonFatalReason)
        switch решение {
        case .none:
            endSleepGuard()   // записи больше нет — маку можно спать
            status = Self.stoppedStatus(autostopReason: autostopReason)
            statusIsError = false
            return
        case .giveUpFatal, .giveUp:
            // ОДИН вход на оба исхода: пока их разводили двумя вызовами,
            // перестановка вызовов местами возвращала дефект круга 3 и не
            // красила ни один тест (круг 4 по коду №332, DS C1)
            daemonFatalReason = nil   // причина уехала в решение; поле исход не переживает
            giveUp(решение)
            return
        case .restart:
            break
        }
        restartAttempts += 1
        if let reason = captureLossReason {
            captureLossReason = nil
            fail(L.t("Захват звука потерян (\(reason)) — восстанавливаю запись (\(restartAttempts) из 3)",
                     "Audio capture lost (\(reason)) — recovering the recording (\(restartAttempts) of 3)",
                     "音频捕获已丢失（\(reason)）——正在恢复录音（\(restartAttempts)/3）"))
        } else {
            fail(L.t("Запись прервалась — восстанавливаю (\(restartAttempts) из 3)", "Recording dropped — recovering (\(restartAttempts) of 3)", "录音中断——恢复中（第 \(restartAttempts)/3 次）"))
        }
        guard let token = lifecycleGate.beginStop() else { return }
        cleanupDisposition = .restart
        publishLifecycle()
        beginCaptureShutdown(token: token)
    }

    /// Процесс жив, но один из обязательных контуров молчит 100с.
    /// Главный hb, STT и аудиовход проверяются отдельно: живой daemon больше
    /// не может прикрыть умершее распознавание зелёным heartbeat.
    private func checkAlive() {
        guard isRunning, let p = process, p.isRunning else { return }
        let now = Date()
        let uptime = ProcessInfo.processInfo.systemUptime
        let wallDelta = now.timeIntervalSince(lastTickWall)
        let uptimeDelta = uptime - lastTickUptime
        lastTickWall = now
        lastTickUptime = uptime
        if PipelineWatchdog.sleptBetweenTicks(wallDelta: wallDelta,
                                              uptimeDelta: uptimeDelta) {
            // Мак спал: все якоря — стенные, после пробуждения каждый из них
            // равен длительности сна, и здоровый демон улетел бы в рестарт
            // (три сна подряд — в giveUp). Перевзводим якоря и даём демону
            // один тик на первый живой hb (ревью 21.08, DeepSeek).
            lastEventAt = now
            if lastSTTProgressAt != nil { lastSTTProgressAt = now }
            if lastAudioInputAt != nil { lastAudioInputAt = now }
            discardNextInputAge = true
            return
        }
        let daemonAge = now.timeIntervalSince(lastEventAt)
        let sttAge = lastSTTProgressAt.map { now.timeIntervalSince($0) }
        var audioAge = lastAudioInputAt.map { now.timeIntervalSince($0) }
        if #available(macOS 13.0, *),
           (systemAudioCapture as? SystemAudioCapture)?.isRestarting == true {
            // Источник пересоздаётся после сбоя ScreenCaptureKit: демон жив,
            // тишина ожидаема, и перезапуск встречи только оборвал бы цикл
            // (круг-1 по PR #383, DeepSeek). Сдастся — сам перезапустит.
            audioAge = nil
        }
        if captureLossExhausted { return }   // бюджет потерь исчерпан, встреча закрыта
        guard PipelineWatchdog.shouldRestart(
            daemonEventAge: daemonAge,
            sttProgressAge: sttAge,
            audioInputAge: audioAge
        ) else { return }
        // Порядок веток: полный молчок демона — первым. sttAge всегда не
        // меньше daemonAge, и прежний порядок при зависании всего процесса
        // валил вину на распознавание (ревью 21.08, Gemini).
        if daemonAge > PipelineWatchdog.timeout {
            fail(L.t("Запись замерла — перезапускаю",
                     "Recording stalled — restarting",
                     "录音停滞——正在重启"))
        } else if let sttAge, sttAge > PipelineWatchdog.timeout {
            fail(L.t("Распознавание замерло — перезапускаю запись",
                     "Transcription stalled — restarting recording",
                     "转写已停滞——正在重启录音"))
        } else {
            fail(L.t("Аудиопоток замер — перезапускаю запись",
                     "Audio input stalled — restarting recording",
                     "音频输入已停滞——正在重启录音"))
        }
        p.terminate()
        DispatchQueue.global().asyncAfter(deadline: .now() + 5.0) {
            if p.isRunning { kill(p.processIdentifier, SIGKILL) }  // SIGTERM дедлок не берёт
        }
    }

    /// Предохранитель на генерацию.
    ///
    /// isHinting снимался ТОЛЬКО событием hint_done от демона. Если Ollama
    /// перезагружала модель или вставала, поток генерации висел на HTTP —
    /// hint_done не приходил никогда, а главный цикл демона продолжал слать
    /// hb, поэтому ни watchdog, ни daemonDied не срабатывали. Кнопки
    /// «Подсказка» и «Протокол» оставались заблокированными до конца встречи,
    /// и спросить было нельзя ровно тогда, когда это нужнее всего.
    private var hintDeadline: Timer?
    private var _lastHintRearm = Date.distantPast

    func armHintTimeout() {   // internal: зовут и extension-файлы (вынос №153)
        hintDeadline?.invalidate()
        hintDeadline = Timer.scheduledTimer(withTimeInterval: 150, repeats: false) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.isHinting else { return }
                self.isHinting = false
                self.fail(L.t("Модель не ответила — попробуйте ещё раз",
                              "The model did not answer — try again",
                              "模型没有响应——请重试"))
            }
        }
    }

    private func disarmHintTimeout() {
        hintDeadline?.invalidate()
        hintDeadline = nil
    }

    /// Крестик на карточке подсказки: ручной ответ нить не гасит (он может
    /// быть нужен до конца встречи), поэтому убрать его с экрана может
    /// только сам человек — или вытеснить следующая авто-подсказка.
    func dismissHint() {
        // посреди ЛЮБОГО живого стрима (ручного или авто) токены через ≤33мс
        // воскресят карточку — крестик в UI в это время спрятан, guard —
        // оборона от гонки «стрим начался между кадром и кликом»
        guard !isHinting, !isAutoHinting else { return }
        hint = ""
        _hintBuf = ""; _hintDoneUptime = -1
        hintIsManual = false
    }

    /// ⏮: хвосты прошлых встреч по текущей теме нити — из графа в нить.
    /// Не занимает панель подсказки: ответ дописывается в нить строками ⏮,
    /// поэтому isHinting не трогаем — подсказку можно просить параллельно.
    /// Состояние ставим до отправки команды: два быстрых клика не успеют
    /// положить в очередь две одинаковые генерации до ответа демона.

    func requestCloud() {
        // cloudOn — единственный тумблер, отправляющий стенограмму с машины.
        // Выключен — не шлём даже по горячей клавише: ⌘⇧⏎ работает и тогда,
        // когда кнопка серая, а демон до правки принимал команду `cloud`ом
        // не глядя на выключатель.
        guard isRunning, cloudOn else { return }
        send("cloud")
    }

    /// Команда демону в stdin. Открыта модулю только потому, что `stop()`
    /// живёт в соседнем файле: снаружи сервиса звать её нельзя — она минует
    /// и lifecycle-гейт, и подтверждение остановки короткой записи.
    func send(_ cmd: String) {
        guard let l = launch, !l.closed,
              let data = (cmd + "\n").data(using: .utf8) else { return }
        try? l.stdinPipe.fileHandleForWriting.write(contentsOf: data)
    }

    private func noteSTTProgress(_ obj: [String: Any]) {
        let now = Date()
        // Сам факт события доказывает жизнь STT даже при несовместимом новом
        // поле телеметрии. Декодер снимка не вправе разоружить watchdog.
        lastSTTProgressAt = now
        var nextHealth = pipelineHealth
        if nextHealth.acceptProgress(obj) != nil {
            pipelineHealth = nextHealth
        }
        if discardNextInputAge {
            // тик сна уже перевзвёл якорь; стенной возраст этого события —
            // эхо сна, не смерть входа. Один пропуск: следующий stt_progress
            // принесёт честный возраст.
            discardNextInputAge = false
            lastAudioInputAt = now
        } else if let age = (obj["input_age_seconds"] as? NSNumber)?.doubleValue {
            // Python присылает возраст последнего кадра, а не свои настенные
            // часы: смена часового пояса не превращается в ложное зависание.
            lastAudioInputAt = now.addingTimeInterval(-max(0, age))
        }
    }

    private func noteHeartbeat(_ obj: [String: Any]) {
        // Главный поток видит зависший native inference, но не является
        // прогрессом STT: lastSTTProgressAt здесь намеренно не двигается.
        var nextHealth = pipelineHealth
        if nextHealth.acceptHeartbeat(obj) != nil {
            pipelineHealth = nextHealth
        }
    }

    /// Тестовый вход: private consume виден extension ЭТОГО файла — сырой
    /// NDJSON-вход не открывается модулю (DS r1 по #473: из consume
    /// достижим stop() живой записи).
    #if DEBUG
    func consumeForTest(_ json: String) { consume(Data((json + "\n").utf8)) }
    var launchForTest: DaemonLaunch? { launch }
    /// Тестовый вход (сбрасывает гейт): запуск «идёт запись» без python и захвата;
    /// `wire: false` — события приходят только из `receiveForTest`.
    func adoptLaunchForTest(_ l: DaemonLaunch, wire: Bool) throws {
        lifecycleGate = RecordingLifecycleGate()
        guard let token = lifecycleGate.beginStart() else { preconditionFailure("гейт не дал старт") }
        beginLaunch(l, wire: wire)
        if wire { try l.process.run() }
        process = l.process
        launch = l
        _ = lifecycleGate.markRecording(token)
        publishLifecycle()
    }

    #endif

    private func consume(_ data: Data) {
        stdoutBuffer.append(data)
        lastEventAt = Date()  // любое событие (включая hb) = демон жив
        while let nl = stdoutBuffer.firstIndex(of: 0x0A) {
            let lineData = stdoutBuffer.prefix(upTo: nl)
            stdoutBuffer.removeSubrange(...nl)
            guard let obj = try? JSONSerialization.jsonObject(with: lineData) as? [String: Any],
                  let type = obj["type"] as? String else { continue }
            let text = obj["text"] as? String ?? ""
            switch type {
            case "stt_progress":
                noteSTTProgress(obj)
            case "hb":
                noteHeartbeat(obj)
            case "status":
                if takeInfoLayer(obj, text) { break }
                status = text
                // Признак сбоя приходит от демона (`error: true`), обычный статус
                // его снимает: раньше флаг был липким — после одного таймаута
                // все дальнейшие «⚡ отвечаю» и «минутки обновлены» шли красным
                statusIsError = obj["error"] as? Bool ?? false
                statusErrorFromDaemon = statusIsError
                // Причина отказа — значением рядом с текстом: по ней решается,
                // имеет ли смысл повтор. Снимается любым не-ошибочным статусом,
                // иначе одна давняя причина запрещала бы перезапуск навсегда.
                daemonFatalReason = statusIsError ? obj["reason"] as? String : nil
                // Липкое — отдельный слой: ключ есть только у липких и у явного
                // снятия; статус без ключа его не трогает (№228). `sticky: false`
                // шлёт демон, когда умерший посреди встречи канал собеседников
                // ожил (№232): снимается ровно СВОЙ слой — тема из `topic`, у
                // демона без темы — потеря канала (№310); слои захвата и
                // уведомлений отбой демона не трогает
                if let sticky = obj["sticky"] as? Bool {
                    let topic = (obj["topic"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? StickyTopic.channelLoss
                    setSticky(topic, sticky ? text : nil)
                }
            case "transcript":
                let spk = obj["speaker"] as? String ?? ""
                let plain = obj["plain"] as? String ?? ""
                // куски одного голоса — в один абзац, а не строкой-«батчем» на каждый
                // 3с-чанк; новый блок только на смене говорящего (или очень длинном)
                if !spk.isEmpty, !plain.isEmpty, let last = _linesShadow.last,
                   last.speaker == spk, last.text.count < 2500 {
                    _linesShadow[_linesShadow.count - 1].text += " " + plain
                } else {
                    _linesShadow.append(TranscriptLine(ts: obj["ts"] as? String ?? "",
                                                       speaker: spk,
                                                       text: plain.isEmpty ? text : plain))
                }
                if _linesShadow.count > 500 { _linesShadow.removeFirst(_linesShadow.count - 500) }
                scheduleLinesFlush()
                restartAttempts = 0  // транскрипция реально идёт — лимит рестартов обнуляем
            case "feed_mode":
                liveFeed = obj["enabled"] as? Bool ?? false
                if !liveFeed { resetManualCorrelation() }
            case "thread":
                liveFeed = obj["live_feed"] as? Bool ?? liveFeed
                if let blocks = obj["blocks"] {
                    feedBlocks = TypedFeedBlock.decode(blocks)
                    feedProtocolFailed = feedBlocks == nil
                } else {
                    feedBlocks = nil
                    feedProtocolFailed = false
                }
                thread = text
                if Self.threadClearsHint(isHinting: isHinting,
                                         isAutoHinting: isAutoHinting,
                                         hintIsManual: hintIsManual,
                                         ageSeconds: _hintDoneUptime < 0 ? .infinity
                                             : ProcessInfo.processInfo.systemUptime - _hintDoneUptime) {
                    // буфер чистим вместе с hint: иначе первый токен следующей
                    // генерации воскрешал стёртое (ревью 16.08, №22);
                    // возраст умирает вместе со своей карточкой (GLM r1)
                    hint = ""; _hintBuf = ""; _hintDoneUptime = -1
                }
            case "autostop":
                // Человек мог нажать «Стоп» за мгновение до события: тогда это
                // его остановка, а не наша — ни баннера, ни чужого статуса.
                guard lifecycle == .recording else { break }
                // Демон решил, что запись пора закончить (тишина или потолок
                // длительности), и ЖДЁТ нашей команды: сам он не выходит —
                // иначе смерть демона выглядела бы крахом записи и мы подняли
                // бы новую встречу поверх забытой. Останавливаем штатно, тем
                // же путём, что кнопка «Стоп».
                let reason = obj["reason"] as? String ?? "silence"
                autostopReason = reason
                MeetingNotificationService.shared.presentAutostop(reason: reason, detail: text)
                stop()
                status = reason == "limit"
                    ? L.t("⏹ Запись остановлена: \(text)",
                          "⏹ Recording stopped: \(text)",
                          "⏹ 录音已停止：\(text)")
                    : L.t("⏹ Запись остановлена автоматически: \(text)",
                          "⏹ Recording stopped automatically: \(text)",
                          "⏹ 录音已自动停止：\(text)")
                clearErrorFlags()   // автостоп — не отказ: чужой флаг ошибки красил строку (DS M3)
            case "autostop_warning":
                // Предупреждение перед автостопом: любая речь его снимает, и
                // тогда демон пришлёт обычный статус «автостоп отменён».
                // Строку статуса перебивают соседние контуры («⚡ отвечаю»,
                // «Минутки…»), а минута на ответ — короткая: когда окна не
                // видно, шлём ещё и баннер (ревью 18.08, GLM).
                status = text
                // поверх липкого слоя — иначе строка про уведомления закрывала предупреждение (DS I3 по #564)
                statusIsError = true
                statusErrorFromDaemon = false
                MeetingNotificationService.shared.presentAutostopWarning(text)
            case "manual":
                acceptManualQuestionFrame(obj)
            case "hint":
                // Демон помечает стрим: manual — запрошен человеком, иначе
                // авто-цикл. Старый демон поля не шлёт — тогда считаем токен
                // ручным, пока ждём ручной стрим, и авто — когда не ждём.
                guard let manual = bindManualStreamFrame(obj) else { break }
                if !manual && isHinting {
                    // хвост уступающего авто-стрима («…⏸»), пока ждём ручной
                    // ответ: раньше вклеивался в его начало — теперь мимо
                    // карточки (демон сам пишет его в лог подсказок)
                    isAutoHinting = true  // его hint_done ещё придёт
                    break
                }
                if !manual && !isAutoHinting {
                    // первый токен нового авто-стрима: карточка уступает —
                    // прежний контент (бриф или прочитанный ручной ответ)
                    // вытесняется свежей подсказкой, а не копится лентой.
                    // Возраст прежней подсказки обнуляем: обрубок стрима
                    // после краха демона наследовал чужой свежий
                    // _hintDoneAt и жил до 180с (DS r1 по #472) — без
                    // своего hint_done возраст = ∞, первый thread гасит.
                    isAutoHinting = true
                    hintIsManual = false
                    _hintDoneUptime = -1
                    _hintBuf = ""; _lastHintUI = .distantPast
                }
                // троттл ~30fps: hint растёт по токену, растущий Text = O(n²)
                _hintBuf += text
                // 150 мс, не кадровые 33: каждый токен-флаш пересобирал
                // ВЕСЬ SuflerView (пять ObservedObject), 30 fps стрима —
                // главный слагаемый шторма №153; глазу поток и на 7 fps
                // непрерывен, а пересборок в 4,5 раза меньше.
                if Date().timeIntervalSince(_lastHintUI) >= 0.15 {
                    hint = _hintBuf; _lastHintUI = Date()
                }
                // Идущая генерация — не зависшая: пока токены приходят, дедлайн
                // отодвигается. Иначе медленный протокол на длинной встрече
                // ловил «Модель не ответила» на 150-й секунде, а токены потом
                // сыпались поверх ошибки (аудит 18.08).
                if manual && isHinting && hintDeadline != nil,
                   Date().timeIntervalSince(_lastHintRearm) >= 5 {
                    _lastHintRearm = Date()
                    armHintTimeout()
                }
            case "transcript_markup":
                // e4b разметил реплики диалога внутри последнего абзаца этого голоса
                let spk = obj["speaker"] as? String ?? ""
                if !spk.isEmpty, !text.isEmpty {
                    for i in stride(from: _linesShadow.count - 1, through: 0, by: -1)
                    where _linesShadow[i].speaker == spk {
                        _linesShadow[i].text = text
                        break
                    }
                    scheduleLinesFlush()
                }
            case "hint_done":
                guard let manual = bindManualStreamFrame(obj) else { break }
                if !manual {
                    isAutoHinting = false
                    _hintDoneUptime = ProcessInfo.processInfo.systemUptime
                    // done уступившего авто, пока ждём ручной ответ: не
                    // флашить чужой хвост и не сбрасывать ручной isHinting
                    if isHinting { break }
                }
                hint = _hintBuf  // финальный флаш хвоста
                isHinting = false
                disarmHintTimeout()
            case "cloud_start", "cloud", "cloud_done":
                // Мёртвый канал: демон не эмитит с #232 (v0.64.1 шлёт лишь
                // cloud_done), ответ идёт в нить (№53). Тихо глотаем — как
                // и default ниже; кейс держит имя канала в коде, чтобы его
                // не «переизобрели» новым событием (GLM M5 по #466).
                break
            case "rename":
                // нейросеть надёжно определила имя: «Собеседник N» → имя,
                // задним числом по всей ленте (стенограмму демон правит сам)
                if let from = obj["from"] as? String,
                   let to = obj["to"] as? String, !from.isEmpty, !to.isEmpty {
                    for i in _linesShadow.indices where _linesShadow[i].speaker == from {
                        _linesShadow[i].speaker = to
                    }
                    scheduleLinesFlush()
                }
            default:
                break  // hb и будущие типы — просто отметка живости выше
            }
        }
    }
}

#endif
