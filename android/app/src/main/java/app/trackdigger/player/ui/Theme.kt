package app.trackdigger.player.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shadow
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.trackdigger.player.R

object TD {
    val night = Color(0xFF0B0820)
    val text = Color(0xFFEDE9FE)
    val muted = Color(0xFFA5A0C8)
    val cyan = Color(0xFF22D3EE)
    val pink = Color(0xFFEC4899)
    val violet = Color(0xFF7C3AED)
    val glass = Color(0x1AFFFFFF)
    val line = Color(0x26FFFFFF)

    /** The one button colour of the web app. */
    val gradient = Brush.linearGradient(listOf(Color(0x997C3AED), Color(0x80EC4899)))

    val font = FontFamily(Font(R.font.jersey15))

    /** Jersey 15 is small for its size, so everything is set a little larger. */
    val type = Typography(
        displaySmall = TextStyle(fontFamily = font, fontSize = 40.sp, color = text),
        headlineMedium = TextStyle(fontFamily = font, fontSize = 32.sp, color = text),
        titleLarge = TextStyle(fontFamily = font, fontSize = 27.sp, color = text),
        titleMedium = TextStyle(fontFamily = font, fontSize = 23.sp, color = text),
        bodyLarge = TextStyle(fontFamily = font, fontSize = 21.sp, color = text),
        bodyMedium = TextStyle(fontFamily = font, fontSize = 19.sp, color = text),
        bodySmall = TextStyle(fontFamily = font, fontSize = 17.sp, color = muted),
        labelLarge = TextStyle(fontFamily = font, fontSize = 20.sp, color = text),
        labelMedium = TextStyle(fontFamily = font, fontSize = 17.sp, color = text),
        labelSmall = TextStyle(fontFamily = font, fontSize = 15.sp, color = muted),
    )

    val outline = Shadow(color = Color(0xFF1A1033), blurRadius = 0f)
}

@Composable
fun TrackDiggerTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = darkColorScheme(
            primary = TD.pink,
            secondary = TD.cyan,
            tertiary = TD.violet,
            background = TD.night,
            surface = Color(0xFF151034),
            onSurface = TD.text,
            onBackground = TD.text,
            onPrimary = Color.White,
        ),
        typography = TD.type,
        content = content,
    )
}

/** The drifting colour field behind everything, toned down for a phone. */
@Composable
fun Backdrop(content: @Composable BoxScope.() -> Unit) {
    Box(
        Modifier
            .background(TD.night)
            .background(
                Brush.radialGradient(
                    listOf(Color(0x557C3AED), Color.Transparent),
                    radius = 1400f,
                    center = androidx.compose.ui.geometry.Offset(0f, 0f),
                ),
            )
            .background(
                Brush.radialGradient(
                    listOf(Color(0x40EC4899), Color.Transparent),
                    radius = 1600f,
                    center = androidx.compose.ui.geometry.Offset(1400f, 2600f),
                ),
            ),
        content = content,
    )
}

fun Modifier.glass(radius: Int = 18): Modifier = this
    .clip(RoundedCornerShape(radius.dp))
    .background(TD.glass)
    .border(1.dp, TD.line, RoundedCornerShape(radius.dp))
