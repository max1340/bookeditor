package io.github.max1340.fb2repair.ui

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.addPathNodes
import androidx.compose.ui.unit.dp

/** Линейные иконки 24×24 в том же стиле, что и на ПК. */
object Icons {
    val Search = icon("M4.5 11a6.5 6.5 0 1 0 13 0a6.5 6.5 0 1 0 -13 0M16 16L20.5 20.5")
    val Plus = icon("M12 5V19M5 12H19")
    val Minus = icon("M5 12H19")
    val Book = icon("M5 4H17A2 2 0 0 1 19 6V20H7A2 2 0 0 1 5 18ZM5 18A2 2 0 0 1 7 16H19")
    val Queue = icon("M4 7H20M4 12H20M4 17H13")
    val Back = icon("M19 12H5M11 6L5 12L11 18")
    val Share = icon("M12 15V4M8 8L12 4L16 8M5 13V19H19V13")
    val Trash = icon("M4.5 7H19.5M9.5 7V4.5H14.5V7M6.5 7L7.5 19.5H16.5L17.5 7")
    val Edit = icon("M4 20L5 15.5L16 4.5L19.5 8L8.5 19L4 20M13.5 7L17 10.5")
    val Close = icon("M6 6L18 18M18 6L6 18")
    val Undo = icon("M8.5 4.5L4 9L8.5 13.5M4 9H14.5A5 5 0 0 1 14.5 19H8")
    val Sort = icon("M4 7H20M7 12H17M10 17H14")
    val Forward = icon("M9 5L16 12L9 19")
    val Check = icon("M5 12.5L10 17.5L19 7")
    val Bookmark = icon("M7 4H17V20L12 15.5L7 20Z")
    val BookmarkSet = icon("M7 4H17V20L12 15.5L7 20Z", filled = true)
    val Contents = icon("M9 6H20M9 12H20M9 18H20M4 6H4.5M4 12H4.5M4 18H4.5")
    val Letters = icon("M3 19L8.5 5L14 19M5 14H12M15.5 19V11M21 19V11M15.5 15a2.75 4 0 1 0 5.5 0a2.75 4 0 1 0 -5.5 0")
    val Settings = icon("M4 7H11M17 7H20M11 7a3 3 0 1 0 6 0a3 3 0 1 0 -6 0M4 17H7M13 17H20M7 17a3 3 0 1 0 6 0a3 3 0 1 0 -6 0")

    private fun icon(path: String, filled: Boolean = false): ImageVector =
        ImageVector.Builder(defaultWidth = 22.dp, defaultHeight = 22.dp, viewportWidth = 24f, viewportHeight = 24f)
            .addPath(
                pathData = addPathNodes(path),
                fill = if (filled) SolidColor(Color.Black) else null,
                stroke = SolidColor(Color.Black),
                strokeLineWidth = 1.6f,
                strokeLineCap = StrokeCap.Round,
                strokeLineJoin = StrokeJoin.Round,
            )
            .build()
}
