package best.anota.beatdance;

import android.content.Context;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import java.io.File;
import org.json.JSONObject;

final class StudioRuntime {
    static final String ENDPOINT = "https://api.anota.best";

    static synchronized JSONObject start(Context context) throws Exception {
        if (!Python.isStarted()) Python.start(new AndroidPlatform(context.getApplicationContext()));
        return new JSONObject(Python.getInstance().getModule("mobile_studio")
            .callAttr("start", new File(context.getFilesDir(), "studio").getAbsolutePath()).toString());
    }

    static JSONObject sync(Context context, String action, JSONObject payload) throws Exception {
        start(context);
        return new JSONObject(Python.getInstance().getModule("mobile_studio")
            .callAttr("sync", action, ENDPOINT, payload.toString()).toString());
    }
}
