package io.github.max1340.fb2repair.ui

import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.FiniteAnimationSpec
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.LocalTextStyle
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp
import io.github.max1340.fb2repair.R

/** Токены настольного интерфейса (frontend/css/tokens.css): монохром, цвет только для статуса и правок. */
@Immutable
data class Palette(
    val app: Color, val surface: Color, val subtle: Color, val line: Color,
    val ink: Color, val ink2: Color, val ink3: Color,
    val accent: Color, val onAccent: Color, val scrim: Color,
    val delInk: Color, val delBg: Color, val addInk: Color, val addBg: Color,
)

private val Light = Palette(
    app = Color(0xFFF8F8F9), surface = Color(0xFFFFFFFF), subtle = Color(0xFFECEEF1), line = Color(0xFFE5E7EB),
    ink = Color(0xFF111214), ink2 = Color(0xFF525760), ink3 = Color(0xFF6B7280),
    accent = Color(0xFF18181B), onAccent = Color(0xFFFFFFFF), scrim = Color(0x73111214),
    delInk = Color(0xFF8A2F2F), delBg = Color(0xFFF5E6E4), addInk = Color(0xFF2F5D43), addBg = Color(0xFFE4EEE7),
)

private val Dark = Palette(
    app = Color(0xFF121315), surface = Color(0xFF1B1C1F), subtle = Color(0xFF26282C), line = Color(0xFF2C2E33),
    ink = Color(0xFFF1F2F4), ink2 = Color(0xFFB3B7BE), ink3 = Color(0xFF9095A0),
    accent = Color(0xFFF1F2F4), onAccent = Color(0xFF111214), scrim = Color(0x99000000),
    delInk = Color(0xFFEBA9A3), delBg = Color(0xFF41211F), addInk = Color(0xFFA5D3B5), addBg = Color(0xFF1D3527),
)

private fun mix(a: Palette, b: Palette, t: Float) = Palette(
    app = lerp(a.app, b.app, t), surface = lerp(a.surface, b.surface, t), subtle = lerp(a.subtle, b.subtle, t),
    line = lerp(a.line, b.line, t), ink = lerp(a.ink, b.ink, t), ink2 = lerp(a.ink2, b.ink2, t), ink3 = lerp(a.ink3, b.ink3, t),
    accent = lerp(a.accent, b.accent, t), onAccent = lerp(a.onAccent, b.onAccent, t), scrim = lerp(a.scrim, b.scrim, t),
    delInk = lerp(a.delInk, b.delInk, t), delBg = lerp(a.delBg, b.delBg, t),
    addInk = lerp(a.addInk, b.addInk, t), addBg = lerp(a.addBg, b.addBg, t),
)

private val LocalPalette = staticCompositionLocalOf { Light }

private val Manrope = FontFamily(
    Font(R.font.manrope_regular, FontWeight.Normal),
    Font(R.font.manrope_medium, FontWeight.Medium),
    Font(R.font.manrope_semibold, FontWeight.SemiBold),
    Font(R.font.manrope_bold, FontWeight.Bold),
)

object Type {
    private val base = TextStyle(fontFamily = Manrope, fontSize = 15.sp, lineHeight = 21.sp)
    val body = base
    val title = base.copy(fontSize = 26.sp, lineHeight = 32.sp, fontWeight = FontWeight.Bold, letterSpacing = (-0.02).em)
    val heading = base.copy(fontSize = 16.sp, fontWeight = FontWeight.SemiBold)
    val item = base.copy(lineHeight = 20.sp, fontWeight = FontWeight.SemiBold)
    val group = base.copy(fontSize = 13.sp, lineHeight = 18.sp, fontWeight = FontWeight.SemiBold)
    val small = base.copy(fontSize = 13.sp, lineHeight = 18.sp)
    val tab = base.copy(fontSize = 14.sp, lineHeight = 20.sp)
    val nav = base.copy(fontSize = 12.sp, lineHeight = 16.sp)
}

/** Длительности и кривая те же, что в интерфейсе ПК. Системное «Убрать анимации» Compose учитывает сам. */
object Motion {
    val Ease = CubicBezierEasing(0.2f, 0.8f, 0.2f, 1f)
    fun <T> fast(): FiniteAnimationSpec<T> = tween(120, easing = Ease)
    fun <T> base(): FiniteAnimationSpec<T> = tween(200, easing = Ease)
    fun <T> slow(): FiniteAnimationSpec<T> = tween(320, easing = Ease)

    /** Смена экрана: старый успевает погаснуть до появления нового, тексты не накладываются. */
    fun <T> screenIn(): FiniteAnimationSpec<T> = tween(230, delayMillis = 90, easing = Ease)
    fun <T> screenOut(): FiniteAnimationSpec<T> = tween(90, easing = Ease)
}

object Studio {
    val colors: Palette @Composable get() = LocalPalette.current
}

@Composable
fun StudioTheme(dark: Boolean, content: @Composable () -> Unit) {
    val shade by animateFloatAsState(if (dark) 1f else 0f, Motion.slow(), label = "theme")
    val p = when (shade) {
        0f -> Light
        1f -> Dark
        else -> mix(Light, Dark, shade)
    }
    val scheme = (if (dark) darkColorScheme() else lightColorScheme()).copy(
        primary = p.accent, onPrimary = p.onAccent, background = p.app, onBackground = p.ink,
        surface = p.surface, onSurface = p.ink, onSurfaceVariant = p.ink2, outline = p.line,
        surfaceContainerLow = p.surface, scrim = p.scrim,
    )
    MaterialTheme(colorScheme = scheme) {
        CompositionLocalProvider(
            LocalPalette provides p,
            LocalContentColor provides p.ink,
            LocalTextStyle provides Type.body,
            content = content,
        )
    }
}
