package org.xass.status;
import android.app.Activity;
import android.content.Intent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.*;
import org.junit.Test;
import org.junit.runner.RunWith;
import static org.junit.Assert.*;
import org.robolectric.*;
import org.robolectric.annotation.*;
import org.robolectric.android.controller.ActivityController;
import static org.robolectric.Shadows.shadowOf;
@RunWith(RobolectricTestRunner.class)
@Config(sdk={29,35}, qualifiers="ru-rRU-w360dp-h720dp-port")
public class NativeSurfaceTest {
    // Use real Activity layouts and an inert result; never send a pairing request or read a document.
    private static <T extends View> T find(View node, Class<T> kind, String title) {
        if (kind.isInstance(node) && (title == null ||
            node.getContentDescription()!=null && title.equals(node.getContentDescription().toString()) ||
            node instanceof TextView && title.equals(((TextView)node).getText().toString()))) return kind.cast(node);
        if(node instanceof ViewGroup){
            ViewGroup group=(ViewGroup)node;
            for (int i=0;i<group.getChildCount();i++){
                T view=find(group.getChildAt(i),kind,title);
                if(view!=null)return view;
            }
        }
        return null;
    }
    private static <T extends View> T get(Activity screen, Class<T> kind, String title) {
        T view=find(screen.findViewById(android.R.id.content),kind,title);
        assertNotNull("Missing "+kind+" "+title,view);
        return view;
    }
    @Test public void dashboardAndConsent() {
        try(ActivityController<StatusActivity> c=Robolectric.buildActivity(StatusActivity.class).setup()){
            StatusActivity a=c.get();
            assertTrue((a.getWindow().getAttributes().flags & WindowManager.LayoutParams.FLAG_SECURE)!=0);
            Button pair=get(a,Button.class,"Подключить");
            assertFalse(pair.isEnabled());
            CheckBox consent=get(a,CheckBox.class,"Разрешаю подключение и отправку статуса на этот сервер");
            consent.performClick();
            assertTrue(pair.isEnabled());
            consent.performClick();
            assertFalse(pair.isEnabled());
            Button play=get(a,Button.class,"Открыть плеер");
            assertTrue(play.isEnabled());
            play.performClick();
            Intent i=shadowOf(a).getNextStartedActivity();
            assertEquals(LibraryActivity.class.getName(),i.getComponent().getClassName());
        }
    }
    @Test public void playerGuardAndPicker() {
        try(ActivityController<LibraryActivity> c=Robolectric.buildActivity(LibraryActivity.class).setup()){
            LibraryActivity a=c.get();
            for(String s:new String[]{"Слушать","Предыдущий трек","Следующий трек"})assertFalse(get(a,Button.class,s).isEnabled());
            assertFalse(get(a,SeekBar.class,null).isEnabled());
            get(a,Button.class,"Выбрать аудиофайлы").performClick();
            Intent picker=shadowOf(a).getNextStartedActivityForResult().intent;
            assertEquals(Intent.ACTION_OPEN_DOCUMENT,picker.getAction());
            assertEquals("audio/*",picker.getType());
            assertTrue(picker.hasCategory(Intent.CATEGORY_OPENABLE));
            assertTrue(picker.getBooleanExtra(Intent.EXTRA_ALLOW_MULTIPLE,false));
            a.onActivityResult(42,Activity.RESULT_CANCELED,null);
            assertFalse(get(a,Button.class,"Слушать").isEnabled());
            a.onActivityResult(42,Activity.RESULT_OK,new Intent().setData(android.net.Uri.parse("https://example.invalid/track")));
            assertFalse(get(a,Button.class,"Слушать").isEnabled());
            assertNotNull(get(a,TextView.class,"Аудиофайлы не выбраны."));
        }
    }
}
