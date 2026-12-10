import com.sun.star.beans.PropertyValue;
import com.sun.star.bridge.XUnoUrlResolver;
import com.sun.star.comp.helper.Bootstrap;
import com.sun.star.container.XIndexAccess;
import com.sun.star.frame.XComponentLoader;
import com.sun.star.frame.XController;
import com.sun.star.frame.XDesktop;
import com.sun.star.frame.XModel;
import com.sun.star.frame.XStorable;
import com.sun.star.lang.XComponent;
import com.sun.star.text.XDocumentIndex;
import com.sun.star.text.XDocumentIndexesSupplier;
import com.sun.star.text.XPageCursor;
import com.sun.star.text.XTextViewCursorSupplier;
import com.sun.star.uno.UnoRuntime;
import com.sun.star.uno.XComponentContext;
import java.io.File;

class UpdateDocxToc {
    private static int getPageCount(XComponent document) throws Exception {
        XModel model = UnoRuntime.queryInterface(XModel.class, document);
        XController controller = model.getCurrentController();
        XTextViewCursorSupplier cursorSupplier = UnoRuntime.queryInterface(
            XTextViewCursorSupplier.class,
            controller
        );
        XPageCursor pageCursor = UnoRuntime.queryInterface(
            XPageCursor.class,
            cursorSupplier.getViewCursor()
        );
        if (pageCursor == null || !pageCursor.jumpToLastPage()) {
            throw new IllegalStateException("LibreOffice could not calculate the document page count.");
        }
        short pages = pageCursor.getPage();
        if (pages < 1) {
            throw new IllegalStateException("LibreOffice returned an invalid document page count.");
        }
        return pages;
    }

    public static void main(String[] args) throws Exception {
        int port = Integer.parseInt(args[0]);
        File file = new File(args[1]);
        XComponentContext localContext = Bootstrap.createInitialComponentContext(null);
        Object resolverObject = localContext.getServiceManager().createInstanceWithContext(
            "com.sun.star.bridge.UnoUrlResolver",
            localContext
        );
        XUnoUrlResolver resolver = UnoRuntime.queryInterface(
            XUnoUrlResolver.class,
            resolverObject
        );
        Object remoteContextObject = resolver.resolve(
            "uno:socket,host=127.0.0.1,port=" + port + ";urp;StarOffice.ComponentContext"
        );
        XComponentContext remoteContext = UnoRuntime.queryInterface(
            XComponentContext.class,
            remoteContextObject
        );
        Object desktopObject = remoteContext.getServiceManager().createInstanceWithContext(
            "com.sun.star.frame.Desktop",
            remoteContext
        );
        XDesktop desktop = UnoRuntime.queryInterface(XDesktop.class, desktopObject);
        XComponentLoader loader = UnoRuntime.queryInterface(
            XComponentLoader.class,
            desktopObject
        );

        PropertyValue hidden = new PropertyValue();
        hidden.Name = "Hidden";
        hidden.Value = Boolean.TRUE;

        XComponent document = null;
        try {
            document = loader.loadComponentFromURL(
                file.toURI().toString(),
                "_blank",
                0,
                new PropertyValue[] {hidden}
            );
            XDocumentIndexesSupplier indexesSupplier = UnoRuntime.queryInterface(
                XDocumentIndexesSupplier.class,
                document
            );
            if (indexesSupplier != null) {
                XIndexAccess indexes = indexesSupplier.getDocumentIndexes();
                for (int i = 0; indexes != null && i < indexes.getCount(); i++) {
                    XDocumentIndex index = UnoRuntime.queryInterface(
                        XDocumentIndex.class,
                        indexes.getByIndex(i)
                    );
                    index.update();
                }
            }
            int pageCount = getPageCount(document);
            XStorable storable = UnoRuntime.queryInterface(XStorable.class, document);
            storable.store();
            System.out.println("PAGE_COUNT=" + pageCount);
        } finally {
            if (document != null) {
                document.dispose();
            }
            desktop.terminate();
        }
    }
}
