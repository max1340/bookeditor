package io.github.max1340.fb2repair.ui

import android.icu.text.CompactDecimalFormat
import android.text.format.DateFormat
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.RoundRect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Period
import io.github.max1340.fb2repair.data.Usage
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

/** Сколько потрачено на ИИ: всего, по времени, по книгам и моделям. [book] — название, если экран об одной книге. */
@Composable
fun UsageScreen(book: String, load: suspend (Period) -> Usage?, onBack: () -> Unit) {
    var period by rememberSaveable { mutableStateOf(if (book.isEmpty()) Period.Month else Period.All) }
    var attempt by remember { mutableIntStateOf(0) }
    var usage by remember { mutableStateOf<Usage?>(null) }
    var failed by remember { mutableStateOf(false) }
    var models by rememberSaveable { mutableStateOf(book.isNotEmpty()) }
    LaunchedEffect(period, attempt) {
        val fresh = load(period)
        failed = fresh == null
        usage = fresh
    }
    Column(Modifier.fillMaxSize().background(Studio.colors.app).statusBarsPadding()) {
        BackHeader(stringResource(R.string.usage), onBack)
        if (book.isNotEmpty()) Text(
            book, Modifier.padding(start = 20.dp, end = 20.dp, bottom = 8.dp), color = Studio.colors.ink2,
            maxLines = 2, overflow = TextOverflow.Ellipsis,
        )
        Tabs(
            listOf(
                Period.Week to stringResource(R.string.period_week),
                Period.Month to stringResource(R.string.period_month),
                Period.All to stringResource(R.string.period_all),
            ),
            period, { period = it }, Modifier.padding(horizontal = 20.dp),
        )
        AnimatedContent(
            usage to failed,
            transitionSpec = { fadeIn(Motion.slow()) togetherWith fadeOut(Motion.fast()) },
            label = "usage",
        ) { (shown, broken) ->
            when {
                broken -> Message(
                    stringResource(R.string.usage_failed), "", stringResource(R.string.retry), { attempt++ },
                )
                shown == null -> Unit
                shown.empty -> Message(stringResource(R.string.usage_empty_title), stringResource(R.string.usage_empty_text))
                else -> Details(shown, book.isNotEmpty(), models) { models = it }
            }
        }
    }
}

@Composable
private fun Details(usage: Usage, oneBook: Boolean, models: Boolean, onModels: (Boolean) -> Unit) {
    val c = Studio.colors
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(start = 20.dp, end = 20.dp, top = 20.dp, bottom = 40.dp)) {
        item(key = "total") {
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(money(usage.cost), style = Type.title.copy(fontSize = 38.sp, lineHeight = 44.sp))
                Text(volume(usage.requests, usage.tokens), style = Type.small, color = c.ink2)
                if (usage.unknown > 0) Text(
                    pluralStringResource(R.plurals.usage_unknown, usage.unknown, usage.unknown), style = Type.small, color = c.ink2,
                )
            }
        }
        if (usage.cost > 0) item(key = "chart") { Chart(usage) }
        item(key = "tabs") {
            Tabs(
                listOfNotNull(
                    (false to stringResource(R.string.usage_books)).takeIf { !oneBook },
                    true to stringResource(R.string.usage_models),
                ),
                models, onModels, Modifier.padding(top = 20.dp),
            )
        }
        items(if (models) usage.models else usage.books, key = { (if (models) "model:" else "book:") + it.id }) { line ->
            Column(Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast())) {
                LineRow(line)
                Divider()
            }
        }
    }
}

@Composable
private fun LineRow(line: Usage.Line) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(vertical = 9.dp),
        horizontalArrangement = Arrangement.spacedBy(16.dp), verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(line.title.ifEmpty { stringResource(R.string.untitled) }, style = Type.item, maxLines = 2, overflow = TextOverflow.Ellipsis)
            Text(volume(line.requests, line.tokens), style = Type.small, color = Studio.colors.ink3)
        }
        // Сумма без единого известного тарифа — не ноль, а неизвестность.
        val unknown = line.cost == 0.0 && line.unknown > 0
        Text(
            if (unknown) stringResource(R.string.price_unknown) else money(line.cost),
            style = if (unknown) Type.small else Type.item, color = if (unknown) Studio.colors.ink3 else Studio.colors.ink,
        )
    }
}

/** Столбики по дням, неделям или месяцам; касание показывает сумму. */
@Composable
private fun Chart(usage: Usage) {
    val c = Studio.colors
    val bars = usage.series
    val top = bars.indices.maxBy { bars[it].cost }
    val max = bars[top].cost
    var picked by remember(usage) { mutableIntStateOf(top) }
    val grow = remember(usage) { Animatable(0f) }
    LaunchedEffect(usage) { grow.animateTo(1f, Motion.slow()) }

    val about = stringResource(R.string.usage_chart, date(bars[top].start, usage.step), money(max))
    Column(Modifier.padding(top = 24.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Text(date(bars[picked].start, usage.step), Modifier.weight(1f), style = Type.small, color = c.ink2)
            Text(money(bars[picked].cost), style = Type.group)
        }
        Canvas(
            Modifier.fillMaxWidth().height(120.dp)
                .semantics { contentDescription = about }
                .pointerInput(usage) { detectTapGestures { picked = barAt(it.x, size.width, bars.size) } }
                .pointerInput(usage) {
                    detectHorizontalDragGestures { change, _ -> picked = barAt(change.position.x, size.width, bars.size) }
                },
        ) {
            val slot = size.width / bars.size
            val width = (slot - minOf(2.dp.toPx(), slot * 0.3f)).coerceAtMost(24.dp.toPx())
            val radius = CornerRadius(minOf(4.dp.toPx(), width / 2))
            val floor = size.height - 1.dp.toPx()
            drawRect(c.line, Offset(0f, floor), Size(size.width, 1.dp.toPx()))
            bars.forEachIndexed { i, bar ->
                if (bar.cost <= 0) return@forEachIndexed
                val height = (floor * (bar.cost / max).toFloat() * grow.value).coerceAtLeast(2.dp.toPx())
                val left = slot * i + (slot - width) / 2
                val shape = Path().apply {
                    addRoundRect(
                        RoundRect(Rect(left, floor - height, left + width, floor), topLeft = radius, topRight = radius)
                    )
                }
                drawPath(shape, if (i == picked) c.ink else c.ink3, alpha = if (i == picked) 1f else 0.55f)
            }
        }
        if (bars.size > 1) Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text(shortDate(bars.first().start, usage.step), style = Type.nav, color = c.ink3)
            Text(shortDate(bars.last().start, usage.step), style = Type.nav, color = c.ink3)
        }
    }
}

/** Сумма в столбце: $0.50, а не $0.5. */
internal fun money(value: Double): String = usd(value).let { if ('.' in it && it.length - it.indexOf('.') < 3) it + "0" else it }

/** Номер столбика под пальцем: зона касания шире самого столбика. */
internal fun barAt(x: Float, width: Int, count: Int): Int = (x / width * count).toInt().coerceIn(0, count - 1)

@Composable
private fun volume(requests: Int, tokens: Long): String =
    pluralStringResource(R.plurals.usage_requests, requests, requests) + ", " +
        stringResource(R.string.usage_tokens, CompactDecimalFormat.getInstance(LocalConfiguration.current.locales[0], CompactDecimalFormat.CompactStyle.SHORT).format(tokens))

@Composable
private fun date(ms: Long, step: String): String = when (step) {
    "week" -> stringResource(R.string.usage_week, formatDate(ms, "dMMMM"))
    "month" -> formatDate(ms, "yyyyLLLL")
    else -> formatDate(ms, "dMMMM")
}

private fun shortDate(ms: Long, step: String) = formatDate(ms, if (step == "month") "yyyyLLL" else "dMMM")

/** Дата в порядке, принятом в языке приложения: «12 декабря», «December 12». */
internal fun formatDate(ms: Long, skeleton: String): String {
    val locale = Locale.getDefault()
    return DateTimeFormatter.ofPattern(DateFormat.getBestDateTimePattern(locale, skeleton), locale)
        .format(Instant.ofEpochMilli(ms).atZone(ZoneId.systemDefault()))
}
