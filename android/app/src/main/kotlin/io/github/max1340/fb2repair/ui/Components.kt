package io.github.max1340.fb2repair.ui

import android.graphics.BitmapFactory
import android.util.Base64
import android.util.LruCache
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicSecureTextField
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.input.KeyboardActionHandler
import androidx.compose.foundation.text.input.TextFieldDecorator
import androidx.compose.foundation.text.input.TextFieldLineLimits
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.error
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** Нажатие в стиле приложения: лёгкое сжатие и подложка вместо волны Material. */
fun Modifier.pressable(
    enabled: Boolean = true,
    role: Role = Role.Button,
    scale: Float = 0.98f,
    label: String? = null,
    onClick: () -> Unit,
): Modifier = composed {
    val source = remember { MutableInteractionSource() }
    val pressed by source.collectIsPressedAsState()
    val s by animateFloatAsState(if (pressed) scale else 1f, Motion.fast(), label = "press")
    val a by animateFloatAsState(if (pressed) 0.7f else 1f, Motion.fast(), label = "pressAlpha")
    graphicsLayer { scaleX = s; scaleY = s; alpha = a }
        .clickable(source, indication = null, enabled = enabled, onClickLabel = label, role = role, onClick = onClick)
}

@Composable
fun StudioButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    primary: Boolean = false,
    enabled: Boolean = true,
) {
    val c = Studio.colors
    val alpha by animateFloatAsState(if (enabled) 1f else 0.4f, Motion.base(), label = "enabled")
    Box(
        modifier
            .fillMaxWidth()
            .pressable(enabled = enabled, onClick = onClick)
            .graphicsLayer { this.alpha = alpha }
            .clip(RoundedCornerShape(12.dp))
            .background(if (primary) c.accent else c.subtle)
            .heightIn(min = 52.dp)
            .padding(horizontal = 14.dp, vertical = 8.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, style = Type.item, color = if (primary) c.onAccent else c.ink)
    }
}

@Composable
fun IconAction(icon: ImageVector, label: String, onClick: () -> Unit, modifier: Modifier = Modifier, enabled: Boolean = true) {
    Box(
        modifier.size(48.dp).pressable(enabled = enabled, scale = 0.9f, onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Icon(icon, contentDescription = label, tint = Studio.colors.ink)
    }
}

/** Действие-ссылка внутри текста экрана. */
@Composable
fun TextAction(text: String, onClick: () -> Unit) = Box(
    Modifier.pressable(onClick = onClick).heightIn(min = 44.dp), contentAlignment = Alignment.CenterStart,
) { Text(text, style = Type.item) }

private val AddressKeyboard = KeyboardOptions(autoCorrectEnabled = false, keyboardType = KeyboardType.Uri)

@Composable
fun StudioField(
    state: TextFieldState, label: String, hint: String, modifier: Modifier = Modifier,
    secret: Boolean = false,
    keyboard: KeyboardOptions = AddressKeyboard,
    error: String = "",
    onDone: (() -> Unit)? = null,
    multiline: Boolean = false,
) {
    val c = Studio.colors
    val source = remember { MutableInteractionSource() }
    val focused by source.collectIsFocusedAsState()
    val border by animateColorAsState(if (error.isNotEmpty()) c.delInk else if (focused) c.ink else c.line, Motion.base(), label = "fieldBorder")
    val shape = RoundedCornerShape(12.dp)
    val style = Type.body.copy(color = c.ink)
    val decorator = TextFieldDecorator { field ->
        Box(
            Modifier.fillMaxWidth().clip(shape).background(c.surface).border(1.dp, border, shape)
                .heightIn(min = 52.dp).padding(horizontal = 14.dp, vertical = if (multiline) 14.dp else 8.dp),
            contentAlignment = if (multiline) Alignment.TopStart else Alignment.CenterStart,
        ) {
            if (state.text.isEmpty()) Text(hint, color = c.ink3, maxLines = 1, overflow = TextOverflow.Ellipsis)
            field()
        }
    }
    val box = Modifier.fillMaxWidth().semantics {
        contentDescription = label.ifEmpty { hint }
        if (error.isNotEmpty()) error(error)
    }
    Column(modifier, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        if (label.isNotEmpty()) Text(label, style = Type.group, color = c.ink2)
        if (secret) BasicSecureTextField(
            state, box, textStyle = style, cursorBrush = SolidColor(c.ink), interactionSource = source, decorator = decorator,
        ) else BasicTextField(
            state, box, textStyle = style, cursorBrush = SolidColor(c.ink), interactionSource = source, decorator = decorator,
            lineLimits = if (multiline) TextFieldLineLimits.MultiLine(minHeightInLines = 5) else TextFieldLineLimits.SingleLine,
            keyboardOptions = keyboard,
            onKeyboardAction = onDone?.let { done -> KeyboardActionHandler { done() } },
        )
        AnimatedVisibility(
            error.isNotEmpty(),
            enter = fadeIn(Motion.base()) + expandVertically(Motion.base()),
            exit = fadeOut(Motion.fast()) + shrinkVertically(Motion.base()),
        ) {
            Text(error, Modifier.semantics { liveRegion = LiveRegionMode.Polite }, style = Type.small, color = c.delInk)
        }
    }
}

@Composable
fun ToggleRow(title: Int, text: Int, on: Boolean, onChange: (Boolean) -> Unit) {
    val c = Studio.colors
    val track by animateColorAsState(if (on) c.accent else c.subtle, Motion.base(), label = "track")
    val thumb by animateColorAsState(if (on) c.onAccent else c.ink3, Motion.base(), label = "thumb")
    val x by animateDpAsState(if (on) 21.dp else 3.dp, Motion.base(), label = "thumbX")
    Row(
        Modifier.fillMaxWidth()
            .toggleable(on, remember { MutableInteractionSource() }, indication = null, role = Role.Switch, onValueChange = onChange)
            .padding(vertical = 14.dp),
        horizontalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Text(stringResource(title))
            Text(stringResource(text), style = Type.small, color = c.ink3)
        }
        Box(Modifier.size(44.dp, 26.dp).clip(RoundedCornerShape(13.dp)).background(track)) {
            Box(Modifier.offset { IntOffset(x.roundToPx(), 3.dp.roundToPx()) }.size(20.dp).clip(RoundedCornerShape(10.dp)).background(thumb))
        }
    }
}

class Choice<T>(val value: T, val title: String, val text: String = "")

/** Выбор одного варианта на нижней панели. [selected] = null — просто список действий. */
@Composable
fun <T> ChoiceSheet(
    title: String, choices: List<Choice<T>>, selected: T?, onSelect: (T) -> Unit, onDismiss: () -> Unit, note: String = "",
) =
    StudioSheet(onDismiss) { close ->
        Text(title, style = Type.heading)
        if (note.isNotEmpty()) Text(note, color = Studio.colors.ink2)
        Column {
            choices.forEachIndexed { i, choice ->
                val on = choice.value == selected
                if (i > 0) Divider()
                Row(
                    Modifier.fillMaxWidth().semantics { if (selected != null) this.selected = on }
                        .pressable { close { onSelect(choice.value) } }.heightIn(min = 56.dp).padding(vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(choice.title, style = Type.item)
                        if (choice.text.isNotEmpty()) Text(choice.text, style = Type.small, color = Studio.colors.ink3)
                    }
                    if (on) Icon(Icons.Check, contentDescription = null, Modifier.padding(start = 12.dp))
                }
            }
        }
    }

/** Вкладки с чертой, которая переезжает к выбранной. */
@Composable
fun <T> Tabs(items: List<Pair<T, String>>, selected: T, onSelect: (T) -> Unit, modifier: Modifier = Modifier) {
    val c = Studio.colors
    val density = LocalDensity.current
    val widths = remember { mutableStateMapOf<T, Dp>() }
    val gap = 20.dp
    val index = items.indexOfFirst { it.first == selected }.coerceAtLeast(0)
    val left = items.take(index).fold(0.dp) { sum, (key, _) -> sum + (widths[key] ?: 0.dp) + gap }
    // На крупном шрифте вкладки не помещаются: они прокручиваются, и выбранная видна целиком.
    val scroll = rememberScrollState()
    val room = scroll.maxValue
    LaunchedEffect(selected, left, room) {
        if (room == 0 || room == Int.MAX_VALUE) return@LaunchedEffect
        val from = with(density) { left.roundToPx() }
        val to = with(density) { (left + (widths[selected] ?: 0.dp)).roundToPx() }
        if (from < scroll.value || to > scroll.value + scroll.viewportSize)
            scroll.animateScrollTo((from + to - scroll.viewportSize) / 2, Motion.base())
    }

    Box(
        modifier.fillMaxWidth().drawBehind {
            drawRect(c.line, Offset(0f, size.height - 1.dp.toPx()), Size(size.width, 1.dp.toPx()))
        }.horizontalScroll(scroll)
    ) {
        Row(horizontalArrangement = Arrangement.spacedBy(gap)) {
            items.forEach { (key, text) ->
                val on = key == selected
                val color by animateColorAsState(if (on) c.ink else c.ink3, Motion.base(), label = "tabColor")
                Box(
                    Modifier
                        .onSizeChanged { widths[key] = with(density) { it.width.toDp() } }
                        .semantics { this.selected = on }
                        .pressable(role = Role.Tab) { onSelect(key) }
                        .heightIn(min = 44.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(text, style = Type.tab, color = color, maxLines = 1,
                        fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal)
                }
            }
        }
        // Черта появляется уже на месте: до измерения вкладок анимировать не от чего.
        if (items.all { it.first in widths }) {
            val x by animateDpAsState(left, Motion.base(), label = "tabX")
            val w by animateDpAsState(widths.getValue(selected), Motion.base(), label = "tabWidth")
            Box(Modifier.align(Alignment.BottomStart).offset { IntOffset(x.roundToPx(), 0) }.width(w).height(2.dp).background(c.ink))
        }
    }
}

/** Подпись и вкладки под ней: выбор одного значения на нижней панели. */
@Composable
fun <T> Options(title: Int, items: List<Pair<T, Int>>, selected: T, onSelect: (T) -> Unit) {
    Text(stringResource(title), Modifier.padding(top = 8.dp), style = Type.group, color = Studio.colors.ink2)
    Tabs(items.map { (value, name) -> value to stringResource(name) }, selected, onSelect)
}

@Composable
fun ProgressLine(fraction: Float, modifier: Modifier = Modifier) {
    val c = Studio.colors
    val f by animateFloatAsState(fraction.coerceIn(0f, 1f), Motion.slow(), label = "progress")
    Box(
        modifier.fillMaxWidth().height(3.dp).clip(RoundedCornerShape(2.dp)).drawBehind {
            drawRect(c.subtle)
            drawRect(c.ink, size = Size(size.width * f, size.height))
        }
    )
}

// -- обложка ------------------------------------------------------------------------------

private val Papers = listOf(
    0xFFF4EFE4 to 0xFF5B4A32, 0xFFE6EBDD to 0xFF3F5A3C, 0xFFE3E8EE to 0xFF34495E, 0xFFF1E4E1 to 0xFF7A3B3B,
    0xFFEFE7D6 to 0xFF6B5426, 0xFFE8E4EE to 0xFF50416E, 0xFFDEEBEA to 0xFF2D5E5B, 0xFFECEAE6 to 0xFF4A4741,
).map { (paper, ink) -> Color(paper) to Color(ink) }

/** Тот же расчёт, что coverTone в utils.js: у книги один оттенок на ПК и на телефоне. */
internal fun coverTone(title: String, author: String): Int {
    val text = title.ifBlank { author }
    var hash = 0
    for (ch in text) hash = hash * 31 + ch.code
    return (hash.toUInt() % 8u).toInt()
}

/** Повторяет computeBookInitials из utils.js. */
internal fun initials(title: String, author: String): String {
    val words = title.ifBlank { author }.ifBlank { "К" }
        .replace(Regex("[«»\"'()\\[\\]._-]+"), " ").trim().split(Regex("\\s+")).filter { it.isNotEmpty() }
    return when {
        words.size >= 2 -> "${words[0][0]}${words[1][0]}"
        words.size == 1 -> words[0].take(2)
        else -> "К"
    }.uppercase()
}

private val covers = object : LruCache<String, ImageBitmap>(24 * 1024 * 1024) {
    override fun sizeOf(key: String, value: ImageBitmap) = value.width * value.height * 4
}

@Composable
private fun rememberCover(url: String): ImageBitmap? {
    if (!url.startsWith("data:")) return null
    return produceState(covers[url], url) {
        if (value == null) value = withContext(Dispatchers.Default) {
            runCatching {
                val raw = Base64.decode(url.substringAfter(','), Base64.DEFAULT)
                BitmapFactory.decodeByteArray(raw, 0, raw.size)?.asImageBitmap()
            }.getOrNull()?.also { covers.put(url, it) }
        }
    }.value
}

@Composable
fun Cover(title: String, author: String, url: String, width: Dp, height: Dp, modifier: Modifier = Modifier) {
    val image = rememberCover(url)
    val (paper, ink) = Papers[coverTone(title, author)]
    val shape = RoundedCornerShape(if (width > 80.dp) 6.dp else 4.dp)
    Box(
        modifier
            .size(width, height)
            .clip(shape)
            .background(paper)
            .border(1.dp, Color.Black.copy(alpha = 0.08f), shape)
            .clearAndSetSemantics { },
        contentAlignment = Alignment.Center,
    ) {
        if (image != null) {
            Image(image, contentDescription = null, contentScale = ContentScale.Crop, modifier = Modifier.matchParentSize())
        } else {
            Text(
                initials(title, author),
                color = ink,
                maxLines = 1,
                overflow = TextOverflow.Clip,
                style = TextStyle(
                    fontFamily = FontFamily.Serif,
                    fontWeight = FontWeight.Bold,
                    fontSize = if (width > 80.dp) 36.sp else 15.sp,
                ),
            )
        }
    }
}
