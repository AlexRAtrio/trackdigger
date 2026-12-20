package app.trackdigger.player.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.GraphicEq
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import app.trackdigger.player.PlaybackService
import app.trackdigger.player.PlayerConnection
import kotlin.math.roundToInt

/** Presets as dB at five points from low to high; spread over however many bands the phone has. */
private val PRESETS = listOf(
    "Flat" to listOf(0f, 0f, 0f, 0f, 0f),
    "Bass boost" to listOf(6f, 4f, 0f, 0f, 0f),
    "Treble boost" to listOf(0f, 0f, 0f, 4f, 6f),
    "Vocal" to listOf(-2f, 0f, 4f, 3f, -1f),
    "Rock" to listOf(4f, 2f, -2f, 2f, 4f),
    "Acoustic" to listOf(3f, 2f, 1f, 2f, 3f),
    "Loud" to listOf(5f, 2f, 0f, 2f, 5f),
)

private fun spread(db: List<Float>, bands: Int, min: Int, max: Int): List<Int> = List(bands) { b ->
    val x = if (bands == 1) 0f else b.toFloat() / (bands - 1) * (db.size - 1)
    val i = x.toInt().coerceAtMost(db.size - 2)
    val v = db[i] + (db[i + 1] - db[i]) * (x - i)
    (v * 100).roundToInt().coerceIn(min, max)
}

private fun label(milliHz: Int): String {
    val hz = milliHz / 1000
    return if (hz >= 1000) "${(hz / 100) / 10.0}k".replace(".0k", "k") else "$hz"
}

@Composable
fun EqualiserButton(p: PlayerConnection) {
    val prefs = PlaybackService.prefs(androidx.compose.ui.platform.LocalContext.current)
    val freqs = prefs.getString(PlaybackService.EQ_FREQS, null)?.split(",")?.mapNotNull { it.toIntOrNull() }
    if (freqs.isNullOrEmpty()) return // this phone has no equaliser
    var open by remember { mutableStateOf(false) }
    val on = prefs.getBoolean(PlaybackService.EQ_ON, false)
    Row(
        Modifier.clip(CircleShape).clickable { open = true }.padding(horizontal = 12.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(Icons.Rounded.GraphicEq, null, tint = if (on) TD.pink else TD.muted)
        Spacer(Modifier.width(6.dp))
        Text(if (on) "Equaliser on" else "Equaliser", style = MaterialTheme.typography.bodyMedium, color = if (on) TD.text else TD.muted)
    }
    if (open) EqualiserDialog(p, freqs) { open = false }
}

@Composable
private fun EqualiserDialog(p: PlayerConnection, freqs: List<Int>, onClose: () -> Unit) {
    val prefs = PlaybackService.prefs(androidx.compose.ui.platform.LocalContext.current)
    val min = prefs.getInt(PlaybackService.EQ_MIN, -1500)
    val max = prefs.getInt(PlaybackService.EQ_MAX, 1500)
    var enabled by remember { mutableStateOf(prefs.getBoolean(PlaybackService.EQ_ON, false)) }
    val levels = remember {
        val saved = prefs.getString(PlaybackService.EQ_LEVELS, "")!!.split(",").mapNotNull { it.toIntOrNull() }
        mutableStateListOf<Int>().apply { addAll(List(freqs.size) { saved.getOrNull(it) ?: 0 }) }
    }
    fun push() = p.setEqualizer(enabled, levels.toIntArray())

    AlertDialog(
        onDismissRequest = onClose,
        confirmButton = { TextButton(onClick = onClose) { Text("Done") } },
        title = { Text("Equaliser") },
        text = {
            Column {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("On", Modifier.weight(1f))
                    Switch(checked = enabled, onCheckedChange = { enabled = it; push() })
                }
                Row(Modifier.horizontalScroll(rememberScrollState()).padding(vertical = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    PRESETS.forEach { (name, db) ->
                        Text(
                            name,
                            Modifier.clip(CircleShape).clickable {
                                val l = spread(db, freqs.size, min, max)
                                l.forEachIndexed { i, v -> levels[i] = v }
                                enabled = true
                                push()
                            }.padding(horizontal = 12.dp, vertical = 6.dp),
                            color = TD.cyan, style = MaterialTheme.typography.bodyMedium,
                        )
                    }
                }
                freqs.forEachIndexed { i, f ->
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Text(label(f) + " Hz", Modifier.width(72.dp), style = MaterialTheme.typography.bodySmall)
                        Slider(
                            value = levels[i].toFloat(),
                            onValueChange = { levels[i] = it.roundToInt(); enabled = true },
                            onValueChangeFinished = { push() },
                            valueRange = min.toFloat()..max.toFloat(),
                            colors = SliderDefaults.colors(thumbColor = TD.pink, activeTrackColor = TD.violet),
                            modifier = Modifier.weight(1f).height(32.dp),
                        )
                        Text("${levels[i] / 100}", Modifier.width(30.dp), style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
        },
    )
}
