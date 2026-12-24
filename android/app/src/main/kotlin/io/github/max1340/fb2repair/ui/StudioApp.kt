package io.github.max1340.fb2repair.ui

import android.Manifest
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.ExperimentalSharedTransitionApi
import androidx.compose.animation.SharedTransitionLayout
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Edit
import io.github.max1340.fb2repair.data.LibraryModel
import io.github.max1340.fb2repair.data.Notice
import io.github.max1340.fb2repair.data.Prefs
import io.github.max1340.fb2repair.data.Reading
import io.github.max1340.fb2repair.data.Target
import io.github.max1340.fb2repair.data.Updater
import io.github.max1340.fb2repair.ui.reader.ReaderActions
import io.github.max1340.fb2repair.ui.reader.ReaderScreen
import kotlinx.coroutines.delay
import java.io.File

private const val LIBRARY = "library"
private const val QUEUE = "queue"
private const val SETTINGS = "settings"
private const val CONNECTION = "connection"
private const val MODELS = "models"
private const val USAGE = "usage"
private const val DICTIONARY = "dictionary"
private const val TRASH = "trash"
private const val ORDER = "order"
private const val TUNING = "tuning"
private const val BOOK = "book/{id}"
private const val BOOK_USAGE = "book/{id}/usage"
private const val BOOK_DATA = "book/{id}/data"
private const val EDITS = "book/{id}/edits"
private const val REVIEW = "book/{id}/review"
private const val READ = "book/{id}/read"
private const val PARAGRAPH = "book/{id}/text/{edit}"
private const val PARAGRAPH_AT = "book/{id}/paragraph/{number}"
private val TABS = setOf(LIBRARY, QUEUE, SETTINGS)

@OptIn(ExperimentalSharedTransitionApi::class)
@Composable
fun StudioApp(model: LibraryModel, prefs: Prefs, updater: Updater, onShare: (File) -> Unit, onInstall: (File) -> Unit) {
    val state by model.state.collectAsStateWithLifecycle()
    val theme by prefs.theme.collectAsStateWithLifecycle()
    val shelfLook by prefs.shelf.collectAsStateWithLifecycle()
    val readings by model.reading.state.collectAsStateWithLifecycle()
    val nav = rememberNavController()
    val route = nav.currentBackStackEntryAsState().value?.destination?.route
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { model.import(it) }
    // Поставщики файлов не знают типа FB2, поэтому фильтр открыт, а формат проверяет движок.
    val add = { picker.launch(arrayOf("*/*")) }

    val folder = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { it?.let(model::saveShelf) }

    val askNotifications = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
    // Обработка идёт в фоне, поэтому о ходе и итоге сообщает уведомление. Отказ работе не мешает.
    val launchRun = { start: () -> Unit ->
        if (Build.VERSION.SDK_INT >= 33) askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        start()
    }
    val open: (String) -> Unit = { nav.navigate(it) { launchSingleTop = true } }

    var notice by remember { mutableStateOf<Notice?>(null) }
    LaunchedEffect(Unit) {
        model.notices.collect {
            notice = it
        }
    }
    // Книга с правками держит в памяти весь свой текст: ушли от книги — отпускаем.
    LaunchedEffect(route) {
        if (route in TABS) model.review.close()
        // Из книги уходят исправить абзац и сразу возвращаются на ту же страницу.
        if (route != null && route != READ && route != PARAGRAPH && route != PARAGRAPH_AT) model.reader.close()
    }
    LaunchedEffect(Unit) { model.imported.collect { nav.openTab(QUEUE) } }
    LaunchedEffect(notice) {
        if (notice != null) {
            delay(if (notice?.undo != null) 6000 else 4500)
            notice = null
        }
    }

    // Большие книги копируются не мгновенно; о быстром импорте говорить незачем.
    var busy by remember { mutableStateOf<Notice?>(null) }
    val importing = stringResource(R.string.importing)
    val noneSaved = stringResource(R.string.shelf_save_none)
    LaunchedEffect(state.importing) {
        if (state.importing) {
            delay(300)
            busy = Notice(importing)
        } else busy = null
    }

    Box(Modifier.fillMaxSize().background(Studio.colors.app)) {
        Column {
            SharedTransitionLayout(Modifier.weight(1f)) {
                NavHost(
                    nav, startDestination = LIBRARY,
                    enterTransition = { fadeIn(Motion.screenIn()) },
                    exitTransition = { fadeOut(Motion.screenOut()) },
                ) {
                    composable(LIBRARY) {
                        LibraryScreen(
                            state, this, onAdd = add,
                            onOpen = { nav.navigate("book/${it.id}") { launchSingleTop = true } },
                            current = remember(state.books, readings) {
                                state.books.filter { !it.missing && it.id in readings }.maxByOrNull { readings.getValue(it.id).time }
                                    ?.let { it to readings.getValue(it.id).percent }
                            },
                            onRead = { open("book/${it.id}/read") },
                            onQueue = { nav.openTab(QUEUE) },
                            onRetry = model::start,
                            onSaveAll = model::saveAll,
                            look = shelfLook, onLook = prefs::setShelf,
                        )
                    }
                    composable(QUEUE) {
                        QueueScreen(state, QueueActions(
                            add = add,
                            run = { launchRun(model::repair) },
                            stop = model::stopRepair,
                            remove = model::removeFromQueue,
                            scenario = model::setScenario,
                            connect = { open(CONNECTION) },
                            models = { open(MODELS) },
                            retry = { ids -> launchRun { model.retryAi(ids) } },
                            library = { nav.openTab(LIBRARY) },
                            output = model::setOutput,
                            language = model::setLanguage,
                        ))
                    }
                    composable(SETTINGS) {
                        SettingsScreen(state, theme, SettingsActions(
                            connection = { open(CONNECTION) },
                            models = { open(MODELS) },
                            usage = { open(USAGE) },
                            dictionary = { open(DICTIONARY) },
                            trash = { open(TRASH) },
                            order = { open(ORDER) },
                            tuning = { open(TUNING) },
                            webLookup = model::setWebLookup,
                            audit = model::setAuditOnAdd,
                            output = model::setOutput,
                            theme = prefs::setTheme,
                            saveShelf = { folder.launch(null) },
                            nothingToSave = { notice = Notice(noneSaved) },
                            report = { model.report(updater.current, onShare) },
                        )) { UpdateRow(updater, state.running, onInstall) }
                    }
                    composable(USAGE) {
                        UsageScreen("", { model.usage(it, "") }, onBack = { nav.popBackStack(USAGE, inclusive = true) })
                    }
                    composable(DICTIONARY) {
                        DictionaryScreen(state.dictionary, model::setDictionary, onBack = { nav.popBackStack(DICTIONARY, inclusive = true) })
                    }
                    composable(TRASH) {
                        TrashScreen(
                            state.trash, model::openTrash, onBack = { nav.popBackStack(TRASH, inclusive = true) },
                            onRestore = model::restoreFromTrash, onDiscard = model::discardFromTrash,
                        )
                    }
                    composable(TUNING) {
                        TuningScreen(
                            state.ai, model::tune, model::setRecheck, model::hosts, onBack = { nav.popBackStack(TUNING, inclusive = true) },
                        )
                    }
                    composable(ORDER) {
                        val order by model.order.state.collectAsStateWithLifecycle()
                        OrderScreen(
                            order, model.order, state.ai.ready, state.ai.autoMerge, model::setAutoMerge,
                            onBook = { open("book/$it") },
                            blank = remember(state.books) { state.books.filter { it.title.isBlank() || it.rawAuthor.isBlank() } },
                            onData = { open("book/$it/data") },
                            onBack = { nav.popBackStack(ORDER, inclusive = true) },
                        )
                    }
                    composable(CONNECTION) {
                        ConnectionScreen(
                            state.ai, state.connecting,
                            onBack = { nav.popBackStack(CONNECTION, inclusive = true) },
                            onConnect = model::connect,
                            onForget = model::forgetKey,
                            onConnected = { needsModel ->
                                if (nav.popBackStack(CONNECTION, inclusive = true) && needsModel) open(MODELS)
                            },
                        )
                    }
                    composable(MODELS) {
                        val close: () -> Unit = { nav.popBackStack(MODELS, inclusive = true) }
                        ModelsScreen(state.ai, close) {
                            model.selectModel(it)
                            close()
                        }
                    }
                    composable(BOOK) { entry ->
                        val id = entry.arguments?.getString("id")
                        val found = state.books.firstOrNull { it.id == id }
                        // Последний вид книги остаётся на экране, пока он закрывается после удаления.
                        var last by remember { mutableStateOf(found) }
                        if (found != null) last = found
                        val close: () -> Unit = { nav.popBackStack(BOOK, inclusive = true) }
                        LaunchedEffect(found == null && !state.loading) {
                            if (found == null && !state.loading) close()
                        }
                        last?.let { book ->
                            BookScreen(
                                book, this, saving = state.saving, exporting = state.exporting,
                                canRepair = !state.running && book.sourceKept && book.status == "done",
                                read = readings[book.id]?.percent,
                                onRead = { open("book/${book.id}/read") },
                                onBack = { close() },
                                onSave = { pending -> model.saveBook(book, pending) },
                                onEdits = { open("book/${book.id}/edits") },
                                onReview = { open("book/${book.id}/review") },
                                onData = { open("book/${book.id}/data") },
                                onUsage = { open("book/${book.id}/usage") },
                                onRepairAgain = { model.repairAgain(book) },
                                onResumeAi = {
                                    when {
                                        !state.ai.connected -> open(CONNECTION)
                                        !state.ai.ready -> open(MODELS)
                                        else -> launchRun { model.resumeAi(book) }
                                    }
                                }.takeIf { !state.running && book.sourceKept },
                                resuming = state.starting,
                                onShare = { format -> model.export(book, format) { onShare(it) } },
                                onSaveTo = { format, target -> model.saveTo(book, format, target) },
                                onRemove = {
                                    close()
                                    model.removeBook(book)
                                },
                            )
                        }
                    }
                    composable(READ) { entry ->
                        val id = entry.arguments?.getString("id").orEmpty()
                        val reader by model.reader.state.collectAsStateWithLifecycle()
                        val look by prefs.look.collectAsStateWithLifecycle()
                        val tip by prefs.tip.collectAsStateWithLifecycle()
                        val review by model.review.state.collectAsStateWithLifecycle()
                        LaunchedEffect(id) { model.reader.open(id) }
                        // Правки читаются вслед за текстом: книга из-за них открывалась бы дольше.
                        val editable = reader.book == id && reader.text?.editable == true
                        LaunchedEffect(id, editable) { if (editable) model.review.open(id) }
                        ReaderScreen(
                            remember { state.books.firstOrNull { it.id == id }?.title }.orEmpty(),
                            reader, readings[id] ?: Reading(), review.edits.takeIf { review.book == id }.orEmpty(), look, theme, tip,
                            ReaderActions(
                                close = { nav.popBackStack(READ, inclusive = true) },
                                retry = { model.reader.open(id) },
                                moved = { place, share ->
                                    model.reading.update(id) { it.copy(place = place, share = share, time = System.currentTimeMillis()) }
                                },
                                bookmarks = { marks -> model.reading.update(id) { it.copy(bookmarks = marks) } },
                                look = prefs::setLook,
                                theme = prefs::setTheme,
                                volumeKeys = { model.reader.onVolumeKey = it },
                                decide = model.review::decide,
                                rewrite = { open("book/$id/text/$it") },
                                correct = { open("book/$id/paragraph/$it") },
                                tipSeen = prefs::forgetTip,
                            ),
                        )
                    }
                    composable(BOOK_USAGE) { entry ->
                        val id = entry.arguments?.getString("id").orEmpty()
                        UsageScreen(
                            state.books.firstOrNull { it.id == id }?.title.orEmpty().ifEmpty { stringResource(R.string.untitled) },
                            { model.usage(it, id) }, onBack = { nav.popBackStack(BOOK_USAGE, inclusive = true) },
                        )
                    }
                    composable(BOOK_DATA) { entry ->
                        val id = entry.arguments?.getString("id")
                        val book = remember { state.books.firstOrNull { it.id == id } }
                        val close: () -> Unit = { nav.popBackStack(BOOK_DATA, inclusive = true) }
                        if (book == null) LaunchedEffect(Unit) { close() }
                        else BookDataScreen(book, state.saving, { data, done -> model.editBook(book, data, done) }, close)
                    }
                    composable(EDITS) { entry ->
                        val id = entry.arguments?.getString("id").orEmpty()
                        val review by model.review.state.collectAsStateWithLifecycle()
                        LaunchedEffect(id) { model.review.open(id) }
                        EditsScreen(
                            review,
                            onBack = { nav.popBackStack(EDITS, inclusive = true) },
                            onReview = { open("book/$id/review") },
                            onDecide = model.review::decide,
                            onAcceptAll = model::acceptDisputed,
                            onRewrite = { open("book/$id/text/$it") },
                            onRetry = { model.review.open(id) },
                        )
                    }
                    composable(REVIEW) { entry ->
                        val id = entry.arguments?.getString("id").orEmpty()
                        val review by model.review.state.collectAsStateWithLifecycle()
                        val book = state.books.firstOrNull { it.id == id }
                        LaunchedEffect(id) { model.review.open(id) }
                        ReviewScreen(book?.title.orEmpty(), review, ReviewActions(
                            close = { nav.popBackStack(REVIEW, inclusive = true) },
                            toBook = { nav.popBackStack(BOOK, inclusive = false) },
                            begin = model.review::begin,
                            step = model.review::step,
                            undo = model.review::undoStep,
                            rewrite = { open("book/$id/text/$it") },
                            save = {
                                // Сохранение и его итог видны на странице книги.
                                if (nav.popBackStack(BOOK, inclusive = false) && book != null) model.saveBook(book)
                            },
                            retry = { model.review.open(id) },
                        ))
                    }
                    composable(PARAGRAPH) { entry ->
                        val id = entry.arguments?.getString("id").orEmpty()
                        val edit = entry.arguments?.getString("edit").orEmpty()
                        val review by model.review.state.collectAsStateWithLifecycle()
                        LaunchedEffect(id) { model.review.open(id) }
                        // Пока экран закрывается, правка уже решена, а подпись под текстом меняться не должна.
                        var shown by remember { mutableStateOf<Edit?>(null) }
                        if (shown == null) shown = review.edits.firstOrNull { it.id == edit }
                        ParagraphScreen(
                            shown, ready = review.book == id && !review.loading,
                            onLoad = { model.review.paragraph(Target(edit)) },
                            onSave = { was, text, done -> model.review.rewrite(Target(edit), was, text, done) },
                            onBack = { nav.popBackStack(PARAGRAPH, inclusive = true) },
                        )
                    }
                    composable(PARAGRAPH_AT) { entry ->
                        val id = entry.arguments?.getString("id").orEmpty()
                        val target = Target("", entry.arguments?.getString("number")?.toIntOrNull() ?: 0)
                        val review by model.review.state.collectAsStateWithLifecycle()
                        LaunchedEffect(id) { model.review.open(id) }
                        ParagraphScreen(
                            null, ready = review.book == id && !review.loading,
                            onLoad = { model.review.paragraph(target) },
                            onSave = { was, text, done -> model.review.rewrite(target, was, text, done) },
                            onBack = { nav.popBackStack(PARAGRAPH_AT, inclusive = true) },
                        )
                    }
                }
            }
            AnimatedVisibility(
                route == null || route in TABS,
                enter = slideInVertically(Motion.base()) { it } + fadeIn(Motion.base()),
                exit = slideOutVertically(Motion.base()) { it } + fadeOut(Motion.base()),
            ) {
                BottomBar(route ?: LIBRARY) { nav.openTab(it) }
            }
        }
        NoticeBar(notice ?: busy, Modifier.align(Alignment.BottomCenter)) { notice = null }
    }
}

private fun NavHostController.openTab(route: String) = navigate(route) {
    popUpTo(graph.findStartDestination().id) { saveState = true }
    launchSingleTop = true
    restoreState = true
}

@Composable
private fun BottomBar(route: String, onSelect: (String) -> Unit) {
    Column(Modifier.background(Studio.colors.surface)) {
        Divider()
        Row(Modifier.fillMaxWidth().navigationBarsPadding().selectableGroup()) {
            BottomTab(Icons.Book, R.string.nav_library, route == LIBRARY, Modifier.weight(1f)) { onSelect(LIBRARY) }
            BottomTab(Icons.Queue, R.string.nav_queue, route == QUEUE, Modifier.weight(1f)) { onSelect(QUEUE) }
            BottomTab(Icons.Settings, R.string.nav_settings, route == SETTINGS, Modifier.weight(1f)) { onSelect(SETTINGS) }
        }
    }
}

@Composable
private fun BottomTab(icon: ImageVector, label: Int, on: Boolean, modifier: Modifier, onClick: () -> Unit) {
    val color by animateColorAsState(if (on) Studio.colors.ink else Studio.colors.ink3, Motion.base(), label = "nav")
    Column(
        modifier.semantics { selected = on }.pressable(role = Role.Tab, scale = 0.94f, onClick = onClick)
            .heightIn(min = 56.dp).padding(top = 9.dp, bottom = 5.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(3.dp),
    ) {
        Icon(icon, contentDescription = null, tint = color)
        Text(stringResource(label), style = Type.nav, color = color, fontWeight = if (on) FontWeight.Bold else FontWeight.Normal)
    }
}

@Composable
private fun NoticeBar(notice: Notice?, modifier: Modifier, onDone: () -> Unit) {
    var last by remember { mutableStateOf(notice) }
    if (notice != null) last = notice
    val c = Studio.colors
    AnimatedVisibility(
        notice != null, modifier,
        enter = slideInVertically(Motion.slow()) { it / 2 } + fadeIn(Motion.base()),
        exit = slideOutVertically(Motion.base()) { it / 2 } + fadeOut(Motion.fast()),
    ) {
        Row(
            Modifier.navigationBarsPadding().padding(start = 16.dp, end = 16.dp, bottom = 76.dp)
                .fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(c.accent)
                .padding(start = 16.dp, end = 8.dp).heightIn(min = 52.dp)
                .semantics { liveRegion = LiveRegionMode.Polite },
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(last?.text.orEmpty(), Modifier.weight(1f).padding(vertical = 10.dp), style = Type.tab, color = c.onAccent)
            last?.undo?.let { undo ->
                Text(
                    stringResource(R.string.undo),
                    Modifier.pressable { undo(); onDone() }.padding(horizontal = 12.dp, vertical = 14.dp),
                    style = Type.tab, fontWeight = FontWeight.Bold, color = c.onAccent,
                )
            }
        }
    }
}
