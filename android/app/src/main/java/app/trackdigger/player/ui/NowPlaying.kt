package app.trackdigger.player.ui

import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Bedtime
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Favorite
import androidx.compose.material.icons.rounded.FavoriteBorder
import androidx.compose.material.icons.rounded.RateReview
import androidx.compose.material.icons.rounded.Pause
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.Repeat
import androidx.compose.material.icons.rounded.RepeatOne
import androidx.compose.material.icons.rounded.Shuffle
import androidx.compose.material.icons.rounded.SkipNext
import androidx.compose.material.icons.rounded.SkipPrevious
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import app.trackdigger.player.PlaybackService
import app.trackdigger.player.PlayerConnection

private fun itemUri(item: MediaItem?): Uri? =
    item?.localConfiguration?.uri ?: item?.requestMetadata?.mediaUri

private fun clock(ms: Long): String = mmss(ms / 1000.0).ifEmpty { "0:00" }

@Composable
fun MiniPlayer(p: PlayerConnection, onOpen: () -> Unit) {
    val item = p.current ?: return
    Column(Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 6.dp).glass(16)) {
        Row(
            Modifier.fillMaxWidth().clickable(onClick = onOpen).padding(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Cover(item.mediaId, itemUri(item), 46.dp, px = 128)
            Spacer(Modifier.width(10.dp))
            Column(Modifier.weight(1f)) {
                Text(item.mediaMetadata.title?.toString() ?: "", maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyLarge)
                Text(item.mediaMetadata.artist?.toString() ?: "", maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
            }
            IconButton(onClick = { p.toggle() }) {
                Icon(if (p.isPlaying) Icons.Rounded.Pause else Icons.Rounded.PlayArrow, "Play or pause", tint = TD.text)
            }
            IconButton(onClick = { p.next() }) { Icon(Icons.Rounded.SkipNext, "Next", tint = TD.text) }
        }
        val frac = if (p.duration > 0) p.position.toFloat() / p.duration else 0f
        Box(Modifier.fillMaxWidth().height(3.dp).background(TD.line)) {
            Box(Modifier.fillMaxWidth(frac.coerceIn(0f, 1f)).height(3.dp).background(TD.gradient))
        }
    }
}

@Composable
fun NowPlaying(
    p: PlayerConnection,
    store: app.trackdigger.player.PlaylistStore,
    onReview: (String, String) -> Unit,
    onArtist: (String) -> Unit,
) {
    val item = p.current
    val listState = rememberLazyListState()
    LaunchedEffect(Unit) { if (p.queueIndex > 0) listState.scrollToItem(p.queueIndex + 1) }
    LazyColumn(Modifier.fillMaxSize(), state = listState) {
        item {
            Column(
                Modifier.fillMaxWidth().padding(20.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Cover(item?.mediaId ?: "none", itemUri(item), 300.dp, radius = 22.dp, px = 900)
                Spacer(Modifier.height(16.dp))
                Text(
                    item?.mediaMetadata?.title?.toString() ?: "Nothing playing",
                    style = MaterialTheme.typography.headlineMedium, textAlign = TextAlign.Center,
                )
                val artist = item?.mediaMetadata?.artist?.toString()
                Text(
                    listOfNotNull(artist, item?.mediaMetadata?.albumTitle?.toString()).joinToString(" · "),
                    style = MaterialTheme.typography.bodyMedium, color = TD.muted, textAlign = TextAlign.Center,
                    modifier = Modifier.clickable(enabled = artist != null) { artist?.let(onArtist) },
                )
                item?.mediaMetadata?.genre?.toString()?.let { g ->
                    Text(
                        "Genre · $g",
                        style = MaterialTheme.typography.bodySmall, color = TD.muted, textAlign = TextAlign.Center,
                    )
                }
                Seek(p)
                Controls(p)
                if (item != null) {
                    val fav = store.isFavourite(item.mediaId)
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Row(
                            Modifier.clip(CircleShape).clickable { store.toggleFavourite(item.mediaId) }
                                .padding(horizontal = 12.dp, vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Icon(
                                if (fav) Icons.Rounded.Favorite else Icons.Rounded.FavoriteBorder, "Favourite",
                                tint = if (fav) TD.pink else TD.muted,
                            )
                            Spacer(Modifier.width(6.dp))
                            Text(if (fav) "Favourite" else "Add to favourites", style = MaterialTheme.typography.bodyMedium, color = if (fav) TD.text else TD.muted)
                        }
                        Row(
                            Modifier.clip(CircleShape).clickable {
                                onReview(
                                    item.mediaId,
                                    listOfNotNull(item.mediaMetadata.artist, item.mediaMetadata.title).joinToString(" – "),
                                )
                            }.padding(horizontal = 12.dp, vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Icon(Icons.Rounded.RateReview, "Send to Review", tint = TD.muted)
                            Spacer(Modifier.width(6.dp))
                            Text("Send to Review", style = MaterialTheme.typography.bodyMedium, color = TD.muted)
                        }
                    }
                }
                SleepTimer(p)
                EqualiserButton(p)
            }
        }
        item { SectionTitle("Queue · ${p.queue.size} songs") }
        itemsIndexed(p.queue, key = { i, q -> "$i:${q.mediaId}" }) { i, q ->
            Row(
                Modifier.fillMaxWidth().clickable { p.jump(i) }.padding(start = 16.dp, end = 4.dp, top = 4.dp, bottom = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text(
                        q.mediaMetadata.title?.toString() ?: "", maxLines = 1, overflow = TextOverflow.Ellipsis,
                        style = MaterialTheme.typography.bodyLarge,
                        color = if (i == p.queueIndex) TD.cyan else if (i < p.queueIndex) TD.muted else TD.text,
                    )
                    Text(q.mediaMetadata.artist?.toString() ?: "", maxLines = 1, style = MaterialTheme.typography.bodySmall)
                }
                if (i != p.queueIndex) {
                    IconButton(onClick = { p.remove(i) }) { Icon(Icons.Rounded.Close, "Remove from queue", tint = TD.muted) }
                }
            }
        }
    }
}

@Composable
private fun Seek(p: PlayerConnection) {
    var dragging by remember { mutableStateOf(false) }
    var drag by remember { mutableFloatStateOf(0f) }
    val dur = p.duration.coerceAtLeast(1L)
    val value = if (dragging) drag else (p.position.toFloat() / dur).coerceIn(0f, 1f)
    Slider(
        value = value,
        onValueChange = { dragging = true; drag = it },
        onValueChangeFinished = { p.seek((drag * dur).toLong()); dragging = false },
        colors = SliderDefaults.colors(thumbColor = TD.pink, activeTrackColor = TD.pink, inactiveTrackColor = TD.line),
        modifier = Modifier.padding(top = 10.dp),
    )
    Row(Modifier.fillMaxWidth()) {
        Text(clock((value * dur).toLong()), style = MaterialTheme.typography.bodySmall)
        Spacer(Modifier.weight(1f))
        Text(clock(p.duration), style = MaterialTheme.typography.bodySmall)
    }
}

@Composable
private fun Controls(p: PlayerConnection) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 8.dp),
        horizontalArrangement = Arrangement.SpaceEvenly, verticalAlignment = Alignment.CenterVertically,
    ) {
        IconButton(onClick = { p.toggleShuffle() }) {
            Icon(Icons.Rounded.Shuffle, "Shuffle", tint = if (p.shuffle) TD.pink else TD.muted)
        }
        IconButton(onClick = { p.previous() }) { Icon(Icons.Rounded.SkipPrevious, "Previous", Modifier.size(36.dp), tint = TD.text) }
        Box(
            Modifier.size(72.dp).clip(CircleShape).background(TD.gradient).clickable { p.toggle() },
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                if (p.isPlaying) Icons.Rounded.Pause else Icons.Rounded.PlayArrow, "Play or pause",
                Modifier.size(44.dp), tint = Color.White,
            )
        }
        IconButton(onClick = { p.next() }) { Icon(Icons.Rounded.SkipNext, "Next", Modifier.size(36.dp), tint = TD.text) }
        IconButton(onClick = { p.cycleRepeat() }) {
            Icon(
                if (p.repeat == Player.REPEAT_MODE_ONE) Icons.Rounded.RepeatOne else Icons.Rounded.Repeat, "Repeat",
                tint = if (p.repeat == Player.REPEAT_MODE_OFF) TD.muted else TD.pink,
            )
        }
    }
}

@Composable
private fun SleepTimer(p: PlayerConnection) {
    var open by remember { mutableStateOf(false) }
    val label = when {
        p.sleepAt == PlaybackService.END_OF_SONG -> "Sleep: end of this song"
        p.sleepAt > 0 -> {
            val left = ((p.sleepAt - System.currentTimeMillis()) / 60_000L).coerceAtLeast(0L) + 1
            "Sleep in $left min"
        }
        else -> "Sleep timer"
    }
    Box {
        Row(
            Modifier.clip(CircleShape).clickable { open = true }.padding(horizontal = 12.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(Icons.Rounded.Bedtime, null, tint = if (p.sleepAt != 0L) TD.pink else TD.muted)
            Spacer(Modifier.width(6.dp))
            Text(label, style = MaterialTheme.typography.bodyMedium, color = if (p.sleepAt != 0L) TD.text else TD.muted)
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            listOf(15, 30, 45, 60, 90).forEach { m ->
                DropdownMenuItem(text = { Text("$m minutes") }, onClick = { open = false; p.sleep(m) })
            }
            DropdownMenuItem(text = { Text("End of this song") }, onClick = { open = false; p.sleep(0) })
            if (p.sleepAt != 0L) {
                DropdownMenuItem(text = { Text("Turn off") }, onClick = { open = false; p.sleep(-1) })
            }
        }
    }
}
