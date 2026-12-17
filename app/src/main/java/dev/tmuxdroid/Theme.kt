package dev.tmuxdroid

import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import android.content.Context
import android.graphics.Typeface
import androidx.compose.ui.text.font.AndroidFont
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontLoadingStrategy
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontVariation
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * The palette: a slate base, and signal colours that each mean one pane state. The state colour is
 * the app's one loud element (the rail on inbox rows and under the thread header); the rest stays quiet.
 */
object Tone {
    val Ink = Color(0xFF14161C)      // background
    val Panel = Color(0xFF1C1F27)    // fields, chips, tool rows
    val Raised = Color(0xFF252935)   // cards, menus
    val Line = Color(0xFF30354A)     // dividers, outlines
    val Text = Color(0xFFE7E9EF)
    val Muted = Color(0xFF8C92A3)
    val NeedsYou = Color(0xFFF0B94A) // agent waiting on a menu
    val Working = Color(0xFF6FA8FF)  // agent busy; also the action colour
    val Ready = Color(0xFF86CFAE)    // agent idle, your turn; connected
    val Live = Color(0xFFB49CFF)     // constantly changing pane
    val Danger = Color(0xFFFF7A7A)   // errors, destructive actions
    val Mine = Color(0xFF243451)     // your messages
}

fun stateColor(state: String?): Color? = when (state) {
    "waiting" -> Tone.NeedsYou
    "working" -> Tone.Working
    "idle" -> Tone.Ready
    else -> null
}

fun stateLabel(state: String?): String? = when (state) {
    "waiting" -> "Needs you"
    "working" -> "Working"
    "idle" -> "Ready"
    else -> null
}

/** IBM Plex Sans for the interface; Plex Mono only for literal terminal text (screens, paths, commands). */
val PlexSans = FontFamily(
    WithFallback(R.font.plex_sans_regular, FontWeight.Normal),
    WithFallback(R.font.plex_sans_medium, FontWeight.Medium),
    WithFallback(R.font.plex_sans_semibold, FontWeight.SemiBold),
)
val PlexMono = FontFamily(
    WithFallback(R.font.plex_mono_regular, FontWeight.Normal),
    WithFallback(R.font.plex_mono_medium, FontWeight.Medium),
)

/**
 * A bundled font whose missing glyphs come from our symbol subset first (⏴⏵⏶⏷: Claude's "⏵⏵ accept
 * edits on"; Android 13's system fonts lack them and drew empty boxes), then from the system fonts.
 */
private class WithFallback(val res: Int, override val weight: FontWeight) :
    AndroidFont(FontLoadingStrategy.Blocking, Loader, FontVariation.Settings()) {
    override val style = FontStyle.Normal

    private object Loader : TypefaceLoader {
        override fun loadBlocking(context: Context, font: AndroidFont): Typeface {
            fun family(id: Int) = android.graphics.fonts.FontFamily.Builder(
                android.graphics.fonts.Font.Builder(context.resources, id).build()).build()
            return Typeface.CustomFallbackBuilder(family((font as WithFallback).res))
                .addCustomFallback(family(R.font.symbols_fallback))
                .setSystemFallback("sans-serif")
                .build()
        }

        override suspend fun awaitLoad(context: Context, font: AndroidFont): Typeface = loadBlocking(context, font)
    }
}

private fun sans(size: Int, line: Int, weight: FontWeight = FontWeight.Normal) =
    TextStyle(fontFamily = PlexSans, fontSize = size.sp, lineHeight = line.sp, fontWeight = weight)

private val type = Typography(
    titleLarge = sans(22, 28, FontWeight.SemiBold),
    titleMedium = sans(17, 22, FontWeight.SemiBold),
    titleSmall = sans(15, 20, FontWeight.Medium),
    bodyLarge = sans(16, 24),
    bodyMedium = sans(15, 22),
    bodySmall = sans(13, 18),
    labelLarge = sans(14, 18, FontWeight.Medium),
    labelMedium = sans(12, 16, FontWeight.Medium),
    labelSmall = sans(11, 14, FontWeight.Medium),
)

/** Monospace text for terminal-literal strings. */
val monoSmall = TextStyle(fontFamily = PlexMono, fontSize = 12.sp, lineHeight = 16.sp)

private val colors = darkColorScheme(
    primary = Tone.Working, onPrimary = Tone.Ink,
    primaryContainer = Tone.Mine, onPrimaryContainer = Tone.Text,
    secondary = Tone.Ready, onSecondary = Tone.Ink,
    tertiary = Tone.Live, onTertiary = Tone.Ink,
    background = Tone.Ink, onBackground = Tone.Text,
    surface = Tone.Ink, onSurface = Tone.Text,
    surfaceVariant = Tone.Panel, onSurfaceVariant = Tone.Muted,
    surfaceContainerLowest = Tone.Ink, surfaceContainerLow = Tone.Panel, surfaceContainer = Tone.Panel,
    surfaceContainerHigh = Tone.Raised, surfaceContainerHighest = Tone.Raised,
    outline = Tone.Line, outlineVariant = Tone.Line,
    error = Tone.Danger, onError = Tone.Ink,
)

private val shapes = Shapes(
    extraSmall = RoundedCornerShape(6.dp),
    small = RoundedCornerShape(8.dp),
    medium = RoundedCornerShape(12.dp),
    large = RoundedCornerShape(16.dp),
    extraLarge = RoundedCornerShape(24.dp),
)

@Composable
fun TdroidTheme(content: @Composable () -> Unit) =
    MaterialTheme(colorScheme = colors, typography = type, shapes = shapes, content = content)
