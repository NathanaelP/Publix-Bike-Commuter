package io.github.nathanaelp.bikecommuter;

import android.content.Intent;
import android.net.Uri;

import androidx.core.content.FileProvider;

import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;

/**
 * Hands a recorded ride (a GPX file the page builds) to Android's share menu,
 * so it can go to email, Drive, a chat or a GPS app. The WebView has no way to
 * download or share a file itself. The file is written to the app's cache,
 * which the FileProvider in AndroidManifest.xml already exposes.
 */
@CapacitorPlugin(name = "RideShare")
public class RideSharePlugin extends Plugin {

    @PluginMethod
    public void shareText(PluginCall call) {
        String filename = call.getString("filename", "ride.gpx");
        String text = call.getString("text", "");
        String mime = call.getString("mime", "application/gpx+xml");
        String title = call.getString("title", "Share ride");
        // Keep the name to a plain file name inside our own folder.
        filename = filename.replaceAll("[^A-Za-z0-9._-]", "_");
        try {
            File dir = new File(getContext().getCacheDir(), "rides");
            if (!dir.exists() && !dir.mkdirs()) {
                call.reject("Could not create the rides folder");
                return;
            }
            File file = new File(dir, filename);
            try (FileOutputStream out = new FileOutputStream(file)) {
                out.write(text.getBytes(StandardCharsets.UTF_8));
            }
            Uri uri = FileProvider.getUriForFile(
                getContext(), getContext().getPackageName() + ".fileprovider", file);
            Intent send = new Intent(Intent.ACTION_SEND);
            send.setType(mime);
            send.putExtra(Intent.EXTRA_STREAM, uri);
            send.putExtra(Intent.EXTRA_SUBJECT, filename);
            send.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            Intent chooser = Intent.createChooser(send, title);
            chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            getActivity().startActivity(chooser);
            call.resolve();
        } catch (Exception e) {
            call.reject("Could not share the ride: " + e.getMessage(), e);
        }
    }
}
