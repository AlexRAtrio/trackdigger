package app.trackdigger.player

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.net.HttpURLConnection
import java.net.URL

data class Update(val version: String, val url: String)

/** Looks on GitHub for a newer release: the app is installed by hand, so it has to say so. */
object Updates {
    private const val LATEST = "https://api.github.com/repos/AlexRAtrio/trackdigger/releases/latest"
    private val json = Json { ignoreUnknownKeys = true }

    @Serializable
    private data class Asset(val name: String, @SerialName("browser_download_url") val url: String)

    @Serializable
    private data class Release(@SerialName("tag_name") val tag: String, val assets: List<Asset> = emptyList())

    /** The newer version, or null (none, or no connection). */
    suspend fun check(installed: String = BuildConfig.VERSION_NAME): Update? = withContext(Dispatchers.IO) {
        try {
            val c = URL(LATEST).openConnection() as HttpURLConnection
            c.connectTimeout = 8000
            c.readTimeout = 8000
            try {
                parse(c.inputStream.use { it.readBytes().decodeToString() }, installed)
            } finally {
                c.disconnect()
            }
        } catch (e: Exception) {
            null
        }
    }

    internal fun parse(body: String, installed: String): Update? {
        val r = json.decodeFromString(Release.serializer(), body)
        if (!r.tag.startsWith("android-v")) return null
        val version = r.tag.removePrefix("android-v")
        val apk = r.assets.firstOrNull { it.name.endsWith(".apk") } ?: return null
        return if (newer(version, installed)) Update(version, apk.url) else null
    }

    internal fun newer(a: String, b: String): Boolean {
        val x = a.split('.').map { it.toIntOrNull() ?: 0 }
        val y = b.split('.').map { it.toIntOrNull() ?: 0 }
        for (i in 0 until maxOf(x.size, y.size)) {
            val d = x.getOrElse(i) { 0 } - y.getOrElse(i) { 0 }
            if (d != 0) return d > 0
        }
        return false
    }
}
