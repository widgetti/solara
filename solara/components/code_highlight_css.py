import ipyvue
import solara


class CodeHighlightCssWidget(ipyvue.VueTemplate):
    template_file = (__file__, "code_highlight_css.vue")


@solara.component
def CodeHighlightCss():
    return CodeHighlightCssWidget.element()
