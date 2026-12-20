package app.trackdigger.player.ui

import android.content.Context
import android.graphics.BitmapFactory
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.util.LruCache
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.trackdigger.player.R
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext

/** Album covers read from the MP3s themselves (TrackDigger embeds them), kept in memory. */
object Covers {
    private val cache = LruCache<String, Any>(300)
    private val none = Any()
    private val gate = Semaphore(3) // a few files at a time keeps scrolling smooth

    suspend fun load(context: Context, key: String, uri: Uri, px: Int): ImageBitmap? {
        cache.get(key)?.let { return if (it === none) null else it as ImageBitmap }
        val bmp = gate.withPermit {
            withContext(Dispatchers.IO) {
                val r = MediaMetadataRetriever()
                try {
                    val bytes = if (uri.toString().endsWith(".jpg", ignoreCase = true)) {
                        context.contentResolver.openInputStream(uri)?.use { it.readBytes() }
                    } else {
                        r.setDataSource(context, uri)
                        r.embeddedPicture
                    } ?: return@withContext null
                    val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                    BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts)
                    var sample = 1
                    while (opts.outWidth / (sample * 2) >= px) sample *= 2
                    BitmapFactory.decodeByteArray(
                        bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = sample },
                    )?.asImageBitmap()
                } catch (e: Exception) {
                    null
                } finally {
                    try { r.release() } catch (_: Exception) {}
                }
            }
        }
        cache.put(key, bmp ?: none)
        return bmp
    }
}

@Composable
fun Cover(key: String, uri: Uri?, size: Dp, radius: Dp = 10.dp, px: Int = 256, round: Boolean = false, label: String? = null) {
    val context = LocalContext.current
    val image by produceState<ImageBitmap?>(null, key) {
        value = if (uri == null) null else Covers.load(context, "$key@$px", uri, px)
    }
    Box(
        Modifier.size(size).clip(if (round) CircleShape else RoundedCornerShape(radius)).background(TD.glass),
        contentAlignment = Alignment.Center,
    ) {
        val img = image
        if (img != null) {
            Image(img, null, Modifier.size(size), contentScale = ContentScale.Crop)
        } else if (label != null && uri == null) {
            // No picture at all: initials on the app gradient, so nobody is left blank.
            val initials = label.split(' ', '&', '-').filter { it.isNotBlank() && it[0].isLetterOrDigit() }
                .take(2).joinToString("") { it.first().uppercase() }.ifEmpty { "?" }
            Box(Modifier.size(size).background(TD.gradient), contentAlignment = Alignment.Center) {
                androidx.compose.material3.Text(
                    initials, color = androidx.compose.ui.graphics.Color.White,
                    fontSize = (size.value * 0.4f).sp,
                )
            }
        } else {
            Image(
                painterResource(R.drawable.logo), null,
                Modifier.size(size * 0.7f), contentScale = ContentScale.Fit, alpha = 0.35f,
            )
        }
    }
}
