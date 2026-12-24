package io.github.max1340.fb2repair.data

import android.net.Uri
import android.os.SystemClock
import android.text.format.Formatter
import android.util.Log
import androidx.compose.runtime.Immutable
import io.github.max1340.fb2repair.App
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.RepairService
import io.github.max1340.fb2repair.engine.Engine
import java.io.File
import java.util.TimeZone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

@Immutable
data class LibraryState(
    val loading: Boolean = true,
    val error: String = "",
    val books: List<Book> = emptyList(),
    val queue: List<QueueItem> = emptyList(),
    val running: Boolean = false,
    val importing: Boolean = false,
    /** Итог последнего запуска, пока в очередь не добавили новую книгу. */
    val finished: RunResult? = null,
    val progress: RunProgress = RunProgress(),
    val ai: AiState = AiState(),
    val estimate: Estimate? = null,
    val connecting: Boolean = false,
    /** Идёт проверка связи с ИИ перед запуском. */
    val starting: Boolean = false,
    val saving: Boolean = false,
    /** Готовится копия книги для отправки или сохранения. */
    val exporting: Boolean = false,
    /** Сколько книг уже скопировано в папку и сколько всего; null — ничего не копируется. */
    val copying: Pair<Int, Int>? = null,
    val output: OutputChoice = OutputChoice.Source,
    /** Слова, которые правка не трогает. */
    val dictionary: List<String> = emptyList(),
    /** null — корзину ещё не открывали. */
    val trash: List<TrashItem>? = null,
) {
    /** Готовые книги, у которых есть файл. */
    val saved get() = books.filter { !it.draft && it.outputPath.isNotEmpty() }
}

/** Сообщение внизу экрана; [undo] возвращает удалённую книгу. */
class Notice(val text: String, val undo: (() -> Unit)? = null)

class LibraryModel(private val app: App, private val engine: Engine, private val prefs: Prefs) {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val importer = Importer(app)
    private val ready = CompletableDeferred<Unit>()
    private val foreground = MutableStateFlow(false)
    private var startJob: Job? = null

    /** Язык сообщений движка. */
    private var language = ""

    /** Готовые книги, которые пользователь поставил в очередь ещё раз. */
    private val again = mutableSetOf<String>()

    val state = MutableStateFlow(LibraryState(output = prefs.output.value))
    private val noticeChannel = Channel<Notice>(Channel.BUFFERED)
    val notices = noticeChannel.receiveAsFlow()
    private val importedChannel = Channel<Unit>(Channel.CONFLATED)

    /** Книги приняты: пора показать очередь. */
    val imported = importedChannel.receiveAsFlow()

    val review: ReviewModel = ReviewModel(engine, scope, ::refresh, onText = { reader.refresh() }) { say(it.ifEmpty { str(R.string.action_failed) }) }

    val order = OrderModel(engine, scope, { block -> ready.await(); guarded(block = block) }, ::refresh, ::report, object : OrderNotices {
        override fun fixed(count: Int, undo: () -> Unit) = tell(app.resources.getQuantityString(R.plurals.order_fixed, count, count), undo)
        override fun merged(into: String, undo: () -> Unit) = tell(str(R.string.order_merged_done, into), undo)
        override fun cleaned(bytes: Long, failed: Int) = tell(
            if (failed > 0) str(R.string.order_cleaned_partly) else str(R.string.order_cleaned, Formatter.formatShortFileSize(app, bytes)),
        )
    })

    val reading = ReadingStore(File(app.filesDir, "reading.json"), scope)
    val reader: ReaderModel = ReaderModel(engine, scope, File(app.cacheDir, "reader"), review::afterDecisions)

    init {
        start()
        scope.launch { keepEstimate() }
    }

    fun start() {
        if (startJob?.isActive == true) return
        state.update { it.copy(loading = true, error = "") }
        startJob = scope.launch {
            try {
                language = str(R.string.engine_lang)
                apply(engine.start())
                ready.complete(Unit)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.e(TAG, "engine start", e)
                Report.note(app, "engine start", e)
                state.update { it.copy(loading = false, error = str(R.string.engine_failed)) }
                return@launch
            }
            listen()
        }
    }

    fun setForeground(value: Boolean) {
        foreground.value = value
        if (!value) reading.flush()
        scope.launch {
            ready.await()
            guarded { engine.setForeground(value) }
        }
    }

    fun import(uris: List<Uri>) {
        if (uris.isEmpty()) return
        scope.launch {
            state.update { it.copy(importing = true) }
            guarded {
                val files = importer.copy(uris)
                ready.await()
                var added = 0
                var duplicates = 0
                if (files.isNotEmpty()) {
                    val result = engine.post(
                        "/api/books/add-paths",
                        JSONObject().put("paths", JSONArray(files.map { it.path })).put("source", "files"),
                    )
                    refresh()
                    added = result.optInt("added")
                    val skipped = result.optJSONArray("skipped_items").mapObjects { it.text("path") }
                    val rejected = result.optJSONArray("rejected_items").mapObjects { it.text("path") }
                    duplicates = skipped.size
                    // Сравниваем по уникальной папке копии: движок мог раскрыть ссылки в пути.
                    importer.discard(files.filter { f -> (skipped + rejected).any { f.parentFile!!.name in it } })
                }
                if (added > 0) {
                    state.update { it.copy(finished = null) }
                    importedChannel.send(Unit)
                }
                when {
                    added == uris.size -> Unit
                    added > 0 -> say(str(R.string.import_partial, added, uris.size))
                    duplicates == uris.size -> say(str(R.string.import_duplicate))
                    else -> say(str(R.string.import_none))
                }
            }
            state.update { it.copy(importing = false) }
        }
    }

    /** Чинит книги очереди по выбранному сценарию. */
    fun repair() {
        if (state.value.starting) return
        state.update { it.copy(starting = true) }
        command {
            try {
                assignFormats()
                val body = options()
                val check = engine.post("/api/processing/preflight", body)
                if (!check.optBoolean("ready")) unreachable(check)
                else if (report(engine.post("/api/processing/start", body))) again.clear()
                refresh()
            } finally {
                state.update { it.copy(starting = false) }
            }
        }
    }

    /** Повторяет ИИ-вычитку книг, которые закончены не полностью: с места обрыва. */
    fun retryAi(ids: List<String>) = command {
        report(engine.post("/api/processing/retry-ai", JSONObject().put("options", JSONObject().put("item_ids", JSONArray(ids)))))
    }

    /** Заканчивает вычитку книги с полки, в том числе после закрытия приложения. */
    fun resumeAi(book: Book) {
        if (state.value.starting) return
        state.update { it.copy(starting = true) }
        command {
            try {
                val result = review.settled(book.id) { engine.post(ReviewModel.path(book.id, "resume")) }
                if (result.has("reason")) unreachable(result)
                else if (report(result)) {
                    state.update { it.copy(finished = null) }
                    refresh()
                    importedChannel.send(Unit)
                }
            } finally {
                state.update { it.copy(starting = false) }
            }
        }
    }

    /** ИИ недоступен: объясняет почему, начинать работу впустую незачем. */
    private suspend fun unreachable(check: JSONObject) =
        say(str(if (check.text("reason") == "auth") R.string.ai_check_auth else R.string.ai_check_offline))

    // Обработанные книги остаются в очереди движка, поэтому запуск всегда называет книги явно.
    private fun options() = JSONObject().put("options", state.value.run { ai.scenario.options(queue.map { it.id }) })

    fun stopRepair() = command { report(engine.post("/api/processing/stop")) }

    fun removeFromQueue(item: QueueItem) = command {
        // Готовая книга остаётся на полке: из очереди уходит только просьба починить её ещё раз.
        if (!again.remove(item.id)) report(engine.post("/api/items/${item.id}/remove"))
    }

    /** Ставит готовую книгу в очередь ещё раз: сценарий и формат выбирают там же, где и для новых книг. */
    fun repairAgain(book: Book) = command {
        val result = engine.post(ReviewModel.path(book.id, "again"))
        if (!report(result)) return@command
        again += result.text("id")
        state.update { it.copy(finished = null) }
        refresh()
        importedChannel.send(Unit)
    }

    fun setOutput(value: OutputChoice) {
        prefs.setOutput(value)
        state.update { it.copy(output = value) }
    }

    /** Язык книги: ru, en, generic (только типографика) или пусто — определить самому. */
    fun setLanguage(item: QueueItem, code: String) = command {
        report(engine.post("/api/items/${item.id}/language", JSONObject().put("language", code)))
    }

    /** Сообщает движку, в каком формате собрать каждую книгу очереди. */
    private suspend fun assignFormats() = state.value.run { queue.groupBy { output.of(it.format) } }.forEach { (format, items) ->
        engine.post(
            "/api/queue/output-format",
            JSONObject().put("ids", JSONArray(items.map { it.id })).put("format", format.lowercase()),
        )
    }

    // -- ИИ ---------------------------------------------------------------------------

    fun setScenario(value: Scenario) {
        state.update { it.copy(ai = it.ai.copy(scenario = value), estimate = null) }
        command { save(value.settings()) }
    }

    fun setWebLookup(value: Boolean) {
        state.update { it.copy(ai = it.ai.copy(webLookup = value)) }
        command { save(JSONObject().put("metadata_web_lookup", value)) }
    }

    fun setAuditOnAdd(value: Boolean) {
        state.update { it.copy(ai = it.ai.copy(auditOnAdd = value)) }
        command { save(JSONObject().put("auto_audit_queue_metadata", value)) }
    }

    fun setRecheck(value: Boolean) {
        state.update { it.copy(ai = it.ai.copy(recheck = value)) }
        command { save(JSONObject().put("verify_review_edits", value)) }
    }

    fun tune(value: Tuning) {
        state.update { it.copy(ai = it.ai.copy(tuning = value)) }
        command { save(value.json()) }
    }

    /** Кто предоставляет выбранную модель OpenRouter; null — список не получен. */
    suspend fun hosts(quiet: Boolean): List<Host>? {
        var hosts: List<Host>? = null
        ready.await()
        guarded(quiet) {
            val result = engine.get("/api/openrouter/endpoints?model=" + Uri.encode(state.value.ai.model))
            if (result.optBoolean("ok")) hosts = result.optJSONArray("endpoints").mapObjects(Host::from)
            else if (!quiet) say(str(R.string.tune_host_failed))
        }
        return hosts
    }

    /** Экран перешёл на другой язык: сообщения движка тоже переходят. */
    fun setLanguage(code: String) = command {
        if (code == language) return@command
        language = code
        save(JSONObject().put("ui_lang", code))
        RepairService.createChannels(app)
    }

    /** Собирает файл с журналом и отдаёт его [onReady]. */
    fun report(version: String, onReady: (File) -> Unit) {
        scope.launch {
            guarded {
                val file = importer.placeForCopy("fb2-repair-report.txt")
                withContext(Dispatchers.IO) { Report.write(app, file, version, state.value.ai) }
                onReady(file)
            }
        }
    }

    fun setAutoMerge(value: Boolean) {
        state.update { it.copy(ai = it.ai.copy(autoMerge = value)) }
        command {
            save(JSONObject().put("auto_normalize_authors", value))
            order.openAuthors()
        }
    }

    /** Проверяет ключ и запоминает его. Пустой [key] — оставить сохранённый. */
    fun connect(provider: Provider, url: String, key: String, onDone: (error: String) -> Unit) {
        if (state.value.connecting) return
        state.update { it.copy(connecting = true) }
        scope.launch {
            var error = str(R.string.action_failed)
            guarded(quiet = true) {
                ready.await()
                val body = JSONObject().put("provider_id", provider.id).put("api_key", key.trim())
                if (provider.id == "custom") body.put("base_url", url.trim())
                val result = engine.post("/api/connection/test", body)
                if (result.optBoolean("ok")) {
                    // Движок сам берёт первую модель списка, она может оказаться дорогой: выбирает пользователь.
                    if (provider.model.isEmpty()) config(provider.id, "model", "")
                    if (state.value.ai.scenario == Scenario.NoAi) save(Scenario.Fast.settings())
                    refresh()
                    error = ""
                } else error = result.text("message").ifEmpty { error }
            }
            state.update { it.copy(connecting = false) }
            onDone(error)
        }
    }

    fun forgetKey(provider: Provider) = command {
        if (report(config(provider.id, "api_key", ""))) say(str(R.string.ai_key_removed))
    }

    fun selectModel(model: AiModel) {
        val provider = state.value.ai.active
        // Выбранный поставщик может не держать другую модель, тогда все запросы кончались бы отказом.
        val tuning = state.value.ai.run { if (model.id == this.model) tuning else tuning.copy(host = "", hostName = "") }
        if (tuning != state.value.ai.tuning) tune(tuning)
        state.update { s ->
            s.copy(
                estimate = null,
                ai = s.ai.copy(providers = s.ai.providers.map { if (it.id == provider) it.copy(model = model.id) else it }),
            )
        }
        command { report(engine.post("/api/providers/$provider/select-model", JSONObject().put("model", model.id))) }
    }

    private suspend fun config(provider: String, key: String, value: String) =
        engine.post("/api/providers/$provider/config", JSONObject().put("patch", JSONObject().put(key, value)))

    private suspend fun save(patch: JSONObject) = report(engine.post("/api/settings", JSONObject().put("patch", patch)))

    /** Смета пересчитывается сама, когда меняются книги, сценарий или модель. */
    private suspend fun keepEstimate() {
        ready.await()
        state.map { s -> if (s.running || !s.ai.scenario.usesAi || !s.ai.ready) null else listOf(s.queue.map { it.id }, s.ai.scenario, s.ai.model, s.output, s.queue.map { it.chosenLanguage }) }
            .distinctUntilChanged()
            .collectLatest { inputs ->
                if (inputs == null || state.value.queue.isEmpty()) return@collectLatest state.update { it.copy(estimate = null) }
                delay(250)
                guarded(quiet = true) {
                    assignFormats()
                    val estimate = Estimate.from(engine.post("/api/processing/cost-estimate", options()))
                    state.update { it.copy(estimate = estimate) }
                }
            }
    }

    /** Записывает исправленную книгу в готовый файл. [pending] — как поступить с непроверенными правками. */
    fun saveBook(book: Book, pending: Decision? = null) {
        if (state.value.saving) return
        state.update { it.copy(saving = true) }
        scope.launch {
            guarded {
                val body = JSONObject()
                if (pending != null) body.put("pending_action", if (pending == Decision.Accepted) "accept" else "reject")
                val saved = review.settled(book.id) { engine.post(ReviewModel.path(book.id, "save"), body) }
                if (report(saved)) say(str(R.string.book_saved))
                refresh()
            }
            state.update { it.copy(saving = false) }
        }
    }

    /** Сохраняет подряд все черновики, в которых нечего решать. */
    fun saveAll() {
        val ready = state.value.books.filter { it.canSave && it.pending == 0 }
        if (state.value.saving || ready.isEmpty()) return
        state.update { it.copy(saving = true) }
        scope.launch {
            guarded {
                var saved = 0
                for (book in ready) {
                    val result = review.settled(book.id) { engine.post(ReviewModel.path(book.id, "save")) }
                    if (!report(result)) break
                    saved++
                    refresh()
                }
                if (saved > 0) say(app.resources.getQuantityString(R.plurals.books_saved, saved, saved))
            }
            state.update { it.copy(saving = false) }
        }
    }

    /** Готовит файл книги в нужном формате и отдаёт его [onReady]. */
    fun export(book: Book, format: String, onReady: suspend (File) -> Unit) {
        if (state.value.exporting) return
        state.update { it.copy(exporting = true) }
        scope.launch {
            guarded {
                val own = File(book.outputPath)
                if (format == book.format) onReady(own)
                else {
                    val copy = importer.placeForCopy(own.nameWithoutExtension + "." + format.lowercase())
                    val body = JSONObject().put("format", format.lowercase()).put("path", copy.path)
                    if (report(engine.post("/api/library/${book.id}/export-copy", body))) onReady(copy)
                }
            }
            state.update { it.copy(exporting = false) }
        }
    }

    /** Сохраняет книгу туда, куда указал пользователь. */
    fun saveTo(book: Book, format: String, target: Uri) = export(book, format) { file ->
        importer.write(file, target)
        say(str(R.string.file_saved))
    }

    /** Кладёт копии всех готовых книг в папку, которую выбрал пользователь. */
    fun saveShelf(folder: Uri) {
        val books = state.value.saved
        if (state.value.copying != null || books.isEmpty()) return
        state.update { it.copy(copying = 0 to books.size) }
        scope.launch {
            guarded {
                val files = books.map { File(it.outputPath).let { file -> file to copyName(it.author, it.title, file) } }
                val result = importer.writeAll(files, folder) { done -> state.update { it.copy(copying = done to books.size) } }
                say(
                    when {
                        result.failed > 0 -> str(R.string.shelf_saved_partly, result.done, result.failed)
                        result.done == 0 -> str(R.string.shelf_saved_before)
                        else -> str(R.string.shelf_saved, result.done)
                    }
                )
            }
            state.update { it.copy(copying = null) }
        }
    }

    /** Меняет название, автора и серию; [onDone] получает тексты ошибок по полям, null — всё записано. */
    fun editBook(book: Book, data: BookData, onDone: (errors: Map<String, String>?) -> Unit) {
        if (state.value.saving) return
        state.update { it.copy(saving = true) }
        scope.launch {
            var errors: Map<String, String>? = emptyMap()
            guarded {
                val body = JSONObject().put("values", data.json())
                val result = review.settled(book.id) { engine.post("/api/library/${book.id}/metadata/edit", body) }
                val fields = result.optJSONObject("errors")
                when {
                    fields != null -> errors = fields.keys().asSequence().associateWith { fields.text(it) }
                    report(result) -> errors = null
                }
                refresh()
            }
            state.update { it.copy(saving = false) }
            onDone(errors)
        }
    }

    // -- словарь, корзина, расходы ----------------------------------------------------

    fun setDictionary(terms: List<String>) {
        state.update { it.copy(dictionary = terms) }
        command { report(engine.post("/api/dictionary/custom", JSONObject().put("terms", JSONArray(terms)))) }
    }

    fun openTrash() = command { showTrash(engine.get("/api/library/trash")) }

    fun restoreFromTrash(item: TrashItem) = command {
        val result = engine.post("/api/library/trash/${item.token}/restore")
        if (report(result)) say(str(R.string.book_restored))
        showTrash(result)
    }

    fun discardFromTrash(item: TrashItem) = command {
        val result = engine.post("/api/library/trash/${item.token}/discard")
        report(result)
        showTrash(result)
    }

    private fun showTrash(result: JSONObject) {
        val items = result.optJSONArray("items") ?: return state.update { it.copy(trash = it.trash ?: emptyList()) }
        state.update { it.copy(trash = items.mapObjects(TrashItem::from)) }
    }

    /** Расходы на ИИ; [bookId] — только по одной книге. null — прочитать не удалось. */
    suspend fun usage(period: Period, bookId: String): Usage? {
        var usage: Usage? = null
        ready.await()
        guarded {
            val now = System.currentTimeMillis()
            val body = JSONObject().put("period", period.id).put("bucket", "auto").put("book_id", bookId)
                .put("tz_offset_min", TimeZone.getDefault().getOffset(now) / 60_000)
            val result = engine.post("/api/usage/stats", body)
            if (report(result)) usage = Usage.from(result)
        }
        return usage
    }

    /** Принимает спорные правки разом; пока видно сообщение, их можно вернуть на проверку. */
    fun acceptDisputed(ids: List<String>) {
        review.decide(ids, Decision.Accepted)
        noticeChannel.trySend(Notice(str(R.string.disputed_accepted, ids.size)) { review.decide(ids, Decision.Pending) })
    }

    /** Готовую книгу убирает в корзину, черновик после подтверждения удаляет совсем. */
    fun removeBook(book: Book) = command {
        val body = JSONObject().put("delete_files", book.draft)
        if (!report(engine.post("/api/library/${book.id}/remove", body))) return@command
        if (book.draft) {
            importer.forget(book.sourcePath)
            reading.forget(book.id)
            say(str(R.string.draft_removed))
            return@command
        }
        refresh()
        val token = engine.get("/api/library/trash").optJSONArray("items")?.optJSONObject(0)?.text("token").orEmpty()
        noticeChannel.send(
            Notice(str(R.string.book_removed), if (token.isEmpty()) null else ({ restore(token) }))
        )
    }

    private fun restore(token: String) = command {
        report(engine.post("/api/library/trash/$token/restore"))
    }

    // -- события движка ---------------------------------------------------------------

    private suspend fun listen() {
        var lastRun = 0L
        while (true) {
            if (state.value.running) lastRun = SystemClock.elapsedRealtime()
            // Свёрнутому приложению без обработки события не нужны. Итог запуска движок присылает
            // чуть позже, чем перестаёт считать себя занятым, поэтому слушаем ещё немного.
            if (SystemClock.elapsedRealtime() - lastRun > TAIL_MS)
                combine(foreground, state) { visible, s -> visible || s.running }.first { it }
            try {
                val events = engine.waitEvents(if (state.value.running || foreground.value) 15.0 else 1.0)
                val progress = events.filter { it.text("type") == "progress" }
                if (progress.isNotEmpty()) state.update { it.with(progress) }
                if (events.any { it.text("type") in REFRESH }) refresh()
                events.forEach { event ->
                    when (event.text("type")) {
                        "run_start" -> state.update { it.copy(finished = null, progress = RunProgress()) }
                        "run_done" -> state.update { it.copy(finished = RunResult.from(event)) }
                        "native_notify" -> RepairService.showResult(app, event.text("title"), event.text("body"))
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.e(TAG, "events", e)
                Report.note(app, "events", e)
                delay(1000)
            }
        }
    }

    private fun LibraryState.with(progress: List<JSONObject>): LibraryState {
        val byBook = progress.associateBy { it.text("item_id") }
        val last = progress.last()
        return copy(
            queue = queue.map { q -> byBook[q.id]?.let { q.copy(percent = it.optInt("pct"), stage = it.text("stage_detail")) } ?: q },
            progress = RunProgress(last.optInt("run_pct"), last.text("eta_text"), last.optBoolean("rate_limit_wait")),
        )
    }

    private suspend fun refresh() = apply(engine.get("/api/state"))

    private fun apply(json: JSONObject) {
        val wasRunning = state.value.running
        val queue = json.optJSONArray("queue").mapObjects(QueueItem::from).filter { it.status != "done" || it.id in again }
        val waiting = queue.map { it.path }.toSet()
        state.update {
            it.copy(
                loading = false,
                // Остановленная книга ждёт в очереди, второй раз на полке она не нужна.
                books = json.optJSONArray("library").mapObjects(Book::from)
                    .filterNot { b -> b.status in UNFINISHED && b.sourcePath in waiting },
                queue = queue,
                running = json.optBoolean("running"),
                ai = AiState.from(json),
                dictionary = json.optJSONObject("settings")?.optJSONArray("custom_dictionary")
                    ?.let { words -> List(words.length()) { i -> words.getString(i) } } ?: it.dictionary,
            )
        }
        if (!wasRunning && state.value.running) RepairService.start(app)
    }

    // -- мелочи -----------------------------------------------------------------------

    private fun command(block: suspend () -> Unit) {
        scope.launch {
            ready.await()
            guarded {
                block()
                refresh()
            }
        }
    }

    private suspend fun guarded(quiet: Boolean = false, block: suspend () -> Unit) {
        try {
            block()
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.e(TAG, "command", e)
            Report.note(app, "command", e)
            if (!quiet) say(str(R.string.action_failed))
        }
    }

    /** Показывает текст отказа движка; true — действие выполнено. */
    private suspend fun report(result: JSONObject): Boolean {
        if (result.optBoolean("ok", true)) return true
        say(result.text("message").ifEmpty { str(R.string.action_failed) })
        return false
    }

    private suspend fun say(text: String) = noticeChannel.send(Notice(text))

    private fun tell(text: String, undo: (() -> Unit)? = null) {
        noticeChannel.trySend(Notice(text, undo))
    }

    private fun str(id: Int, vararg args: Any) = app.getString(id, *args)

    private companion object {
        const val TAG = "Library"
        const val TAIL_MS = 5000L
        val UNFINISHED = setOf("stopped", "paused", "running", "pending")
        val REFRESH = setOf(
            "import_done", "queue_dropped", "queue_updated", "queue_item_meta",
            "run_start", "file_start", "file_done", "run_done", "library_error",
        )
    }
}
