package io.github.max1340.fb2repair.ui

import android.app.LocaleManager
import android.os.Build
import android.os.LocaleList
import android.text.format.Formatter
import android.util.Log
import androidx.annotation.RequiresApi
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.foundation.text.input.rememberTextFieldState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.UriHandler
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.AiModel
import io.github.max1340.fb2repair.data.AiState
import io.github.max1340.fb2repair.data.LibraryState
import io.github.max1340.fb2repair.data.OutputChoice
import io.github.max1340.fb2repair.data.Provider
import io.github.max1340.fb2repair.data.REPO_PAGE
import io.github.max1340.fb2repair.data.ThemeChoice
import io.github.max1340.fb2repair.data.UpdatePhase
import io.github.max1340.fb2repair.data.UpdateState
import io.github.max1340.fb2repair.data.Updater
import io.github.max1340.fb2repair.data.releasePage
import java.io.File
import java.math.BigDecimal
import java.math.RoundingMode

class SettingsActions(
    val connection: () -> Unit,
    val models: () -> Unit,
    val usage: () -> Unit,
    val dictionary: () -> Unit,
    val trash: () -> Unit,
    val order: () -> Unit,
    val tuning: () -> Unit,
    val webLookup: (Boolean) -> Unit,
    val audit: (Boolean) -> Unit,
    val output: (OutputChoice) -> Unit,
    val theme: (ThemeChoice) -> Unit,
    val saveShelf: () -> Unit,
    val nothingToSave: () -> Unit,
    val report: () -> Unit,
)

@Composable
fun SettingsScreen(state: LibraryState, theme: ThemeChoice, on: SettingsActions, update: @Composable () -> Unit) {
    val ai = state.ai
    var sheet by remember { mutableStateOf("") }
    if (sheet == "output") OutputSheet(state.output, on.output) { sheet = "" }
    if (sheet == "theme") ChoiceSheet(
        stringResource(R.string.theme), ThemeChoice.entries.map { Choice(it, themeName(it)) }, theme, on.theme, { sheet = "" },
    )
    val browser = LocalUriHandler.current
    if (sheet == "report") ConfirmSheet(
        stringResource(R.string.report), stringResource(R.string.report_text),
        stringResource(R.string.report_send), onConfirm = on.report, onDismiss = { sheet = "" },
        second = stringResource(R.string.report_page), onSecond = { openPage(browser, "$REPO_PAGE/issues/new") },
    )
    val saved = state.saved.size
    if (sheet == "shelf") ConfirmSheet(
        stringResource(R.string.shelf_save), stringResource(R.string.shelf_save_text, saved),
        stringResource(R.string.shelf_save_pick), onConfirm = on.saveShelf, onDismiss = { sheet = "" },
    )
    Column(Modifier.fillMaxSize().background(Studio.colors.app).statusBarsPadding()) {
        Header(stringResource(R.string.nav_settings))
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(start = 20.dp, end = 20.dp, bottom = 24.dp)) {
            LinkRow(stringResource(R.string.theme), themeName(theme)) { sheet = "theme" }
            if (Build.VERSION.SDK_INT >= 33) {
                Divider()
                LanguageRow()
            }
            Group(R.string.settings_ai)
            LinkRow(
                stringResource(R.string.ai_connection),
                ai.provider?.takeIf { ai.connected }?.let { providerName(it) } ?: stringResource(R.string.ai_not_connected),
                on.connection,
            )
            Divider()
            LinkRow(
                stringResource(R.string.ai_model),
                ai.modelName.takeIf { ai.ready } ?: stringResource(R.string.ai_model_none),
                if (ai.connected) on.models else on.connection,
            )
            Divider()
            LinkRow(stringResource(R.string.usage), "", on.usage)
            Divider()
            LinkRow(stringResource(R.string.tune), "", on.tuning)
            Group(R.string.settings_books)
            LinkRow(stringResource(R.string.output), outputName(state.output)) { sheet = "output" }
            Divider()
            LinkRow(
                stringResource(R.string.dictionary),
                if (state.dictionary.isEmpty()) "" else state.dictionary.size.toString(), on.dictionary,
            )
            Divider()
            LinkRow(stringResource(R.string.order), "", on.order)
            Divider()
            LinkRow(stringResource(R.string.trash), "", on.trash)
            Divider()
            LinkRow(
                stringResource(R.string.shelf_save),
                state.copying?.let { (done, all) -> stringResource(R.string.position, done, all) }.orEmpty(),
            ) { if (state.copying == null) if (saved > 0) sheet = "shelf" else on.nothingToSave() }
            Group(R.string.settings_book_data)
            ToggleRow(R.string.set_web_lookup, R.string.set_web_lookup_text, ai.webLookup, on.webLookup)
            Divider()
            ToggleRow(R.string.set_audit, R.string.set_audit_text, ai.auditOnAdd, on.audit)
            Group(R.string.settings_about)
            update()
            Divider()
            LinkRow(stringResource(R.string.report), "") { sheet = "report" }
            Divider()
            LinkRow(stringResource(R.string.licenses), "") { openPage(browser, "$REPO_PAGE/blob/main/android/THIRD_PARTY_NOTICES.md") }
        }
    }
}

/** Языки называются на самих себе: иначе вернуться со случайно выбранного трудно. */
private val Languages = listOf("ru" to "Русский", "en" to "English")

@RequiresApi(33)
@Composable
private fun LanguageRow() {
    val manager = LocalContext.current.getSystemService(LocaleManager::class.java)
    val chosen = manager.applicationLocales.get(0)?.language.orEmpty()
    val system = stringResource(R.string.theme_system)
    var opened by remember { mutableStateOf(false) }
    if (opened) ChoiceSheet(
        stringResource(R.string.language), listOf(Choice("", system)) + Languages.map { (code, name) -> Choice(code, name) }, chosen,
        { manager.applicationLocales = LocaleList.forLanguageTags(it) }, { opened = false },
    )
    LinkRow(stringResource(R.string.language), Languages.firstOrNull { it.first == chosen }?.second ?: system) { opened = true }
}

@Composable
internal fun themeName(theme: ThemeChoice) = stringResource(
    when (theme) {
        ThemeChoice.Light -> R.string.theme_light
        ThemeChoice.Dark -> R.string.theme_dark
        ThemeChoice.System -> R.string.theme_system
    }
)

@Composable
fun outputName(output: OutputChoice) = when (output) {
    OutputChoice.Source -> stringResource(R.string.output_source)
    OutputChoice.Fb2 -> "FB2"
    OutputChoice.Epub -> "EPUB"
}

/** Формат готовых книг: выбирается и в настройках, и перед запуском. */
@Composable
fun OutputSheet(selected: OutputChoice, onSelect: (OutputChoice) -> Unit, onDismiss: () -> Unit) = ChoiceSheet(
    stringResource(R.string.output),
    listOf(
        Choice(OutputChoice.Source, stringResource(R.string.output_source), stringResource(R.string.output_source_text)),
        Choice(OutputChoice.Fb2, "FB2", stringResource(R.string.output_fb2_text)),
        Choice(OutputChoice.Epub, "EPUB", stringResource(R.string.output_epub_text)),
    ),
    selected, onSelect, onDismiss,
)

/** Версия приложения и её обновление. */
@Composable
fun UpdateRow(updater: Updater, running: Boolean, onInstall: (File) -> Unit) {
    val state by updater.state.collectAsStateWithLifecycle()
    var opened by remember { mutableStateOf(false) }
    // Ответ проверки открывается сам, только если её ждут на этом экране.
    var asked by remember { mutableStateOf(false) }
    LaunchedEffect(state.phase) {
        if (asked && state.phase == UpdatePhase.Found) opened = true
        if (state.phase != UpdatePhase.Checking && state.phase != UpdatePhase.Idle) asked = false
    }
    LinkRow(
        stringResource(R.string.version, updater.current),
        when (state.phase) {
            UpdatePhase.Idle -> stringResource(R.string.update_check)
            UpdatePhase.Checking -> stringResource(R.string.update_checking)
            UpdatePhase.None -> stringResource(R.string.update_none)
            UpdatePhase.CheckFailed -> stringResource(R.string.update_failed)
            UpdatePhase.Loading -> stringResource(R.string.update_loading, state.percent)
            UpdatePhase.Found, UpdatePhase.LoadFailed, UpdatePhase.Ready -> stringResource(R.string.update_found, state.version)
        },
    ) {
        when (state.phase) {
            UpdatePhase.Idle, UpdatePhase.None, UpdatePhase.CheckFailed -> {
                asked = true
                updater.check()
            }
            UpdatePhase.Checking -> Unit
            else -> opened = true
        }
    }
    if (opened) UpdateSheet(state, running, updater, onInstall) { opened = false }
}

@Composable
private fun UpdateSheet(
    state: UpdateState, running: Boolean, updater: Updater, onInstall: (File) -> Unit, onDismiss: () -> Unit,
) = StudioSheet(onDismiss) { close ->
    val browser = LocalUriHandler.current
    val size = Formatter.formatShortFileSize(LocalContext.current, state.size)
    // Файл скачан, пока панель открыта: сразу предлагаем установку.
    var loading by remember { mutableStateOf(state.phase == UpdatePhase.Loading) }
    LaunchedEffect(state.phase, running) {
        if (state.phase == UpdatePhase.Loading) loading = true
        if (state.phase == UpdatePhase.Ready && loading && !running) {
            loading = false
            state.file?.let(onInstall)
        }
    }
    Text(stringResource(R.string.update_title, state.version), style = Type.heading)
    AnimatedContent(
        state.phase, transitionSpec = { fadeIn(Motion.base()) togetherWith fadeOut(Motion.fast()) }, label = "update",
    ) { phase ->
        Column(Modifier.fillMaxWidth(), Arrangement.spacedBy(12.dp)) {
            Text(
                when (phase) {
                    UpdatePhase.Loading -> stringResource(R.string.update_loading, state.percent)
                    UpdatePhase.LoadFailed -> stringResource(R.string.update_load_failed)
                    UpdatePhase.Ready -> stringResource(if (running) R.string.update_wait else R.string.update_ready)
                    else -> stringResource(R.string.update_text)
                },
                Modifier.semantics { if (phase != UpdatePhase.Loading) liveRegion = LiveRegionMode.Polite },
                color = Studio.colors.ink2,
            )
            if (phase == UpdatePhase.Loading) ProgressLine(state.percent / 100f)
            if (phase == UpdatePhase.Found) TextAction(stringResource(R.string.update_news)) {
                openPage(browser, releasePage(state.version))
            }
        }
    }
    Spacer(Modifier.height(6.dp))
    when (state.phase) {
        UpdatePhase.Loading -> StudioButton(stringResource(R.string.update_cancel), updater::cancel)
        UpdatePhase.Ready -> StudioButton(
            stringResource(R.string.update_install), { state.file?.let { file -> close { onInstall(file) } } },
            primary = true, enabled = !running,
        )
        else -> StudioButton(stringResource(R.string.update_download, size), updater::download, primary = true)
    }
}

@Composable
internal fun Group(title: Int) = Text(
    stringResource(title), Modifier.padding(top = 18.dp, bottom = 4.dp).semantics { heading() },
    style = Type.group, color = Studio.colors.ink2,
)

/** Строка «название — значение», которая открывает другой экран. */
@Composable
fun LinkRow(title: String, value: String, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().pressable(onClick = onClick).heightIn(min = 52.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // Длинное значение, которое не помещается рядом с названием, переходит под него.
        FlowRow(Modifier.weight(1f).padding(vertical = 6.dp), Arrangement.SpaceBetween, itemVerticalAlignment = Alignment.CenterVertically) {
            Text(title, Modifier.padding(end = 12.dp))
            AnimatedContent(
                value, transitionSpec = { fadeIn(Motion.base()) togetherWith fadeOut(Motion.fast()) using null },
                contentAlignment = Alignment.CenterEnd, label = "value",
            ) { shown -> Text(shown, style = Type.item, maxLines = 2, overflow = TextOverflow.Ellipsis) }
        }
        Icon(Icons.Forward, contentDescription = null, Modifier.size(18.dp), tint = Studio.colors.ink3)
    }
}

// -- подключение --------------------------------------------------------------------------

@Composable
fun ConnectionScreen(
    ai: AiState,
    connecting: Boolean,
    onBack: () -> Unit,
    onConnect: (Provider, url: String, key: String, onDone: (String) -> Unit) -> Unit,
    onForget: (Provider) -> Unit,
    onConnected: (needsModel: Boolean) -> Unit,
) {
    var id by rememberSaveable { mutableStateOf(ai.active) }
    val provider = ai.providers.firstOrNull { it.id == id } ?: ai.providers.firstOrNull() ?: return
    // Ключ не сохраняем вместе с состоянием экрана: оно уходит в систему открытым текстом.
    val keys = remember { mutableMapOf<String, TextFieldState>() }
    val key = keys.getOrPut(provider.id) { TextFieldState() }
    val url = rememberTextFieldState(ai.providers.firstOrNull { it.id == "custom" }?.url.orEmpty())
    var error by remember(provider.id) { mutableStateOf("") }
    val browser = LocalUriHandler.current

    Page(stringResource(R.string.ai_connection_title), onBack, bottom = {
        val allowed = !connecting && (key.text.isNotBlank() || provider.hasKey || !provider.needsKey)
        StudioButton(
            stringResource(if (connecting) R.string.ai_checking else R.string.ai_connect),
            {
                error = ""
                onConnect(provider, url.text.toString(), key.text.toString()) { message ->
                    error = message
                    if (message.isEmpty()) onConnected(provider.model.isEmpty())
                }
            },
            primary = true, enabled = allowed,
        )
    }) {
        Tabs(ai.providers.map { it.id to providerName(it) }, provider.id, { id = it })
        AnimatedContent(
            provider.id,
            transitionSpec = { fadeIn(Motion.screenIn()) togetherWith fadeOut(Motion.screenOut()) },
            label = "provider",
        ) { shown ->
            Column(Modifier.padding(top = 18.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
                Text(stringResource(aboutProvider(shown)), color = Studio.colors.ink2)
                if (shown == "custom") StudioField(url, stringResource(R.string.ai_url), "https://api.example.com/v1")
                StudioField(
                    keys.getOrPut(shown) { TextFieldState() }, stringResource(R.string.ai_key),
                    if (ai.providers.first { it.id == shown }.hasKey) stringResource(R.string.ai_key_saved) else "",
                    secret = true,
                )
                keyPage(shown)?.let { page ->
                    TextAction(stringResource(R.string.ai_key_where)) { openPage(browser, page) }
                }
            }
        }
        AnimatedVisibility(
            error.isNotEmpty(),
            enter = fadeIn(Motion.base()) + expandVertically(Motion.base()),
            exit = fadeOut(Motion.fast()) + shrinkVertically(Motion.base()),
        ) {
            Text(
                error, Modifier.padding(top = 14.dp).semantics { liveRegion = LiveRegionMode.Polite },
                color = Studio.colors.delInk,
            )
        }
        Text(
            stringResource(R.string.ai_privacy), Modifier.padding(top = 20.dp),
            style = Type.small, color = Studio.colors.ink3,
        )
        if (provider.hasKey) TextAction(stringResource(R.string.ai_key_remove)) { onForget(provider) }
    }
}

// На телефоне может не быть браузера.
private fun openPage(browser: UriHandler, page: String) {
    try {
        browser.openUri(page)
    } catch (e: IllegalArgumentException) {
        Log.w("Settings", "no browser", e)
    }
}

/** Движок переводит не все названия, а «Свой API» — не имя собственное. */
@Composable
private fun providerName(p: Provider) = if (p.id == "custom") stringResource(R.string.ai_custom) else p.label

private fun aboutProvider(id: String) = when (id) {
    "openrouter" -> R.string.ai_about_openrouter
    "google" -> R.string.ai_about_google
    else -> R.string.ai_about_custom
}

private fun keyPage(id: String) = when (id) {
    "openrouter" -> "https://openrouter.ai/keys"
    "google" -> "https://aistudio.google.com/apikey"
    else -> null
}

/** Экран второго уровня: «Назад», заголовок, прокрутка и кнопка над клавиатурой. */
@Composable
internal fun Page(title: String, onBack: () -> Unit, bottom: @Composable () -> Unit, content: @Composable () -> Unit) {
    Column(Modifier.fillMaxSize().background(Studio.colors.app).statusBarsPadding().navigationBarsPadding().imePadding()) {
        BackHeader(title, onBack)
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 20.dp)) { content() }
        Box(Modifier.padding(horizontal = 20.dp, vertical = 12.dp)) { bottom() }
    }
}

@Composable
fun BackHeader(title: String, onBack: () -> Unit, actions: @Composable () -> Unit = {}) {
    Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(start = 6.dp, end = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        IconAction(Icons.Back, stringResource(R.string.back), onBack)
        Text(title, Modifier.weight(1f).semantics { heading() }, style = Type.heading)
        actions()
    }
}

// -- выбор модели -------------------------------------------------------------------------

/** Модели, подходящие под запрос; выбранная стоит первой, пока ничего не ищут. */
internal fun findModels(models: List<AiModel>, query: String, selected: String): List<AiModel> {
    val words = query.lowercase().split(' ').filter { it.isNotBlank() }
    if (words.isEmpty()) return models.sortedByDescending { it.id == selected }
    return models.filter { m -> "${m.name} ${m.id}".lowercase().let { text -> words.all { it in text } } }
}

@Composable
fun ModelsScreen(ai: AiState, onBack: () -> Unit, onSelect: (AiModel) -> Unit) {
    val query = rememberTextFieldState()
    // Порядок не меняется в момент выбора: строка не должна уезжать из-под пальца.
    val first = remember { ai.model }
    val found = findModels(ai.models, query.text.toString(), first)
    Column(Modifier.fillMaxSize().background(Studio.colors.app).statusBarsPadding().imePadding()) {
        BackHeader(stringResource(R.string.ai_models_title), onBack)
        StudioField(query, "", stringResource(R.string.ai_models_search), Modifier.padding(horizontal = 20.dp))
        LazyColumn(Modifier.fillMaxSize().padding(top = 8.dp), contentPadding = PaddingValues(start = 20.dp, end = 20.dp, bottom = 40.dp)) {
            if (found.isEmpty()) item(key = "nothing") {
                Text(stringResource(R.string.empty_search), Modifier.padding(top = 20.dp), color = Studio.colors.ink2)
            }
            items(found, key = { it.id }) { model ->
                Column(Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast())) {
                    ModelRow(model, on = model.id == ai.model) { onSelect(model) }
                    Divider()
                }
            }
        }
    }
}

@Composable
private fun ModelRow(model: AiModel, on: Boolean, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().semantics { selected = on }.pressable(onClick = onClick).heightIn(min = 60.dp).padding(vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(model.name, style = Type.item, maxLines = 2, overflow = TextOverflow.Ellipsis)
            Text(priceText(model.input, model.output), style = Type.small, color = Studio.colors.ink3)
        }
        AnimatedVisibility(on, enter = fadeIn(Motion.base()), exit = fadeOut(Motion.fast())) {
            Icon(Icons.Check, contentDescription = null, Modifier.padding(start = 12.dp))
        }
    }
}

@Composable
internal fun priceText(input: Double?, output: Double?): String = when {
    input == null || output == null -> stringResource(R.string.price_unknown)
    input == 0.0 && output == 0.0 -> stringResource(R.string.price_free)
    // У OpenRouter отрицательная цена значит «зависит от выбранной модели».
    input < 0 || output < 0 -> stringResource(R.string.price_varies)
    else -> stringResource(R.string.price_per_million, usd(input), usd(output))
}

/** $0.004, $0.25, $12: две значащие цифры после нуля, без лишних нулей. */
internal fun usd(value: Double): String {
    if (value <= 0.0) return "$0"
    val digits = if (value < 1) 2 - BigDecimal(value).round(java.math.MathContext(1, RoundingMode.DOWN)).let { it.precision() - it.scale() } else 2
    return "$" + BigDecimal(value).setScale(digits.coerceIn(2, 6), RoundingMode.HALF_UP).stripTrailingZeros().toPlainString()
}
