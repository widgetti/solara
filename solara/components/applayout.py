from typing import Callable, Dict, List, Optional, Tuple, Union, cast

import reacton
import reacton.core
import reacton.ipyvuetify as v
import reacton.utils
from reacton.core import Element

import solara
import solara.lab
from solara.util import IPYVUETIFY_V3

from . import title as t


@solara.component
def AppIcon(open=False, on_click=None, **kwargs):
    def click(*ignore):
        on_click()

    if IPYVUETIFY_V3:
        kwargs.setdefault("children", [v.Icon(children=[kwargs.get("icon") or "mdi-menu"])])
    icon = v.AppBarNavIcon(**kwargs)
    v.use_event(icon, "click", click)
    return icon


should_use_embed = solara.create_context(False)
PortalElements = Dict[str, List[Tuple[int, Element]]]


def _set_sidebar_default(updater: Callable[[PortalElements], PortalElements]):
    pass


class ElementPortal:
    def __init__(self):
        self.context = solara.create_context(_set_sidebar_default)

    # TODO: can we generalize the use of 'portals' ? (i.e. transporting elements from one place to another)
    def use_portal(self) -> List[Element]:
        portal_elements, set_portal_elements = solara.use_state(cast(PortalElements, {}))
        self.context.provide(set_portal_elements)  # type: ignore

        portal_elements_flat: List[Tuple[int, Element]] = []
        for uuid, value in portal_elements.items():
            portal_elements_flat.extend(value)
        portal_elements_flat.sort(key=lambda x: x[0])
        return [e[1] for e in portal_elements_flat]

    def use_portal_add(self, children: List[Element], offset: int):
        key = solara.use_unique_key(prefix="portal-")
        set_portal_elements = solara.use_context(self.context)
        values: List[Tuple[int, Element]] = []
        for i, child in enumerate(children):
            values.append((offset + i, child))

        # updates we do when children/offset changes
        def add():
            # we use the update function method, to avoid stale data
            def update_dict(portal_elements):
                portal_elements_updated = portal_elements.copy()
                portal_elements_updated[key] = values
                return portal_elements_updated

            set_portal_elements(update_dict)

        solara.use_effect(add, [values])

        # cleanup we only need to do after component removal
        def add_cleanup():
            def cleanup():
                def without(portal_elements):
                    portal_elements_restored = portal_elements.copy()
                    portal_elements_restored.pop(key, None)
                    return portal_elements_restored

                set_portal_elements(without)

            return cleanup

        solara.use_effect(add_cleanup, [])


sidebar_portal = ElementPortal()
appbar_portal = ElementPortal()
apptitle_portal = ElementPortal()


@solara.component
def AppBar(children=[]):
    """Puts its children in the app bar of the AppLayout (or any layout that supports it).

    This component does not need to be a direct child of the AppLayout, it can be at any level in your component tree.

    If a [Tabs](/documentation/components/lab/tabs) component is used as direct child of the app bar, it will be shown under the app bar.

    ## Example showing an app bar
    ```solara
    import solara

    @solara.component
    def Page():
        logged_in, set_logged_in = solara.use_state(False)
        def toggle_login():
            set_logged_in(not logged_in)

        with solara.AppBar():
            icon_name = "mdi-logout" if logged_in else "mdi-login"
            solara.Button(icon_name=icon_name , on_click=toggle_login, icon=True)
        with solara.Column():
            if logged_in:
                solara.Info("You are logged in")
            else:
                solara.Error("You are logged out")
    ```
    """
    # TODO: generalize this, this is also used in title
    level = 0
    rc = reacton.core.get_render_context()
    context = rc.context
    while context and context.parent:
        level += 1
        context = context.parent
    offset = 2**level
    appbar_portal.use_portal_add(children, offset)

    return solara.Div(style="display; none")


@solara.component
def AppBarTitle(children=[]):
    """Puts its children in the title section of the AppBar (or any layout that supports it).

    This component does not need to be a direct child of the AppBar, it can be at any level in your component tree.

    ## Example

    ```solara
    import solara

    @solara.component
    def Page():
        with solara.AppBarTitle():
            solara.Text("Hi there")
            solara.Button("Click me", outlined=True, classes=["mx-2"])
    ```
    """
    level = 0
    rc = reacton.core.get_render_context()
    context = rc.context
    while context and context.parent:
        level += 1
        context = context.parent
    offset = 2**level
    apptitle_portal.use_portal_add(children, offset)

    return solara.Div(style="display; none")


@solara.component
def Sidebar(children=[]):
    """Puts its children in the sidebar of the AppLayout (or any layout that supports it).
    This component does not need to be a direct child of the AppLayout, it can be at any level in your component tree.

    On the solara.dev website and in the Jupyter notebook, the sidebar is shown in a dialog instead (embedded mode)

    ## Example showing a sidebar (embedded mode)
    ```solara
    import solara

    @solara.component
    def Page():
        with solara.Column() as main:
            with solara.Sidebar():
                solara.Markdown("## I am in the sidebar")
                solara.SliderInt(label="Ideal for placing controls")
            solara.Info("I'm in the main content area, put your main content here")
        return main
    ```


    """
    # TODO: generalize this, this is also used in title
    level = 0
    rc = reacton.core.get_render_context()
    context = rc.context
    while context and context.parent:
        level += 1
        context = context.parent
    offset = 2**level
    sidebar_portal.use_portal_add(children, offset)

    return solara.Div(style="display; none")


@solara.component
def AppLayout(
    children=[],
    sidebar_open=True,
    title=None,
    navigation=True,
    toolbar_dark=True,
    color: Optional[str] = "primary",
    classes: List[str] = [],
    style: Optional[Union[str, Dict[str, str]]] = None,
):
    """The default layout for Solara apps. It consists of an toolbar bar, a sidebar and a main content area.

     * The title of the app is set using the [Title](/documentation/components/page/title) component.
     * The sidebar content is set using the [Sidebar](/documentation/components/layout/sidebar) component.
     * The content is set by the `Page` component provided by the user.

    This component is usually not used directly, but rather through via the [Layout system](/documentation/advanced/howto/layout).

    The sidebar is only added when the AppLayout has more than one child.

    ```python
    with AppLayout(title="My App"):
        with v.Card():
            ...  # sidebar content
        with v.Card():
            ...  # main content
    ```

    # Arguments

     * `children`: The children of the AppLayout. The first child is used as the sidebar content, the rest as the main content.
     * `sidebar_open`: Whether the sidebar is open or not.
     * `title`: The title of the app shown in the app bar, can also be set using the [Title](/documentation/components/page/title) component.
     * `toolbar_dark`: Whether the toolbar should be dark or not.
     * `navigation`: Whether the navigation tabs based on routing should be shown.
     * `color`: The color of the toolbar.
     * `classes`: List of CSS classes to apply to the direct parent of the childred.
     * `style`: CSS style to apply to the direct parent of the children. If style is None we use a default style of "height: 100%; overflow: auto;"
        and add 12px of padding when the sidebar of titlebar is visible. This will make sure your app gets scrollbars when need.
    """
    route, routes = solara.use_route()
    paths = [solara.resolve_path(r, level=0) for r in routes]
    location = solara.use_context(solara.routing._location_context)
    embedded_mode = solara.use_context(should_use_embed)
    fullscreen, set_fullscreen = solara.use_state(False)
    # we cannot nest AppLayouts, so we can use the context to set the embedded mode
    should_use_embed.provide(True)
    index = routes.index(route) if route else None

    sidebar_open, set_sidebar_open = solara.use_state_or_update(sidebar_open)
    # remove the appbar from the children
    children_without_portal_sources = [c for c in children if c.component != AppBar]
    use_drawer = len(children_without_portal_sources) > 1
    children_content = children
    children_sidebar = []
    if use_drawer:
        child_sidebar = children_without_portal_sources.pop(0)
        children_sidebar = [child_sidebar]
        children_content = [c for c in children if c is not child_sidebar]
    children_sidebar = children_sidebar + sidebar_portal.use_portal()
    children_appbar = appbar_portal.use_portal()
    if children_sidebar:
        use_drawer = True
    title = t.use_title_get() or title
    children_appbartitle = apptitle_portal.use_portal()
    v_slots = []

    tabs_element = None
    for child_appbar in children_appbar.copy():
        if child_appbar.component == solara.lab.Tabs:
            if tabs_element is not None:
                raise ValueError("Only one Tabs component is allowed in the AppBar")
            tabs_element = child_appbar
            children_appbar.remove(tabs_element)

    show_app_bar = (title and (len(routes) > 1 and navigation)) or bool(children_appbar) or bool(use_drawer) or bool(children_appbartitle) or bool(tabs_element)

    if style is None:
        style = {"height": "100%", "max-height": "100%", "overflow": "auto"}
        # if style is None, we choose a default style based on whether we are seeing the appbar, etc
        if show_app_bar or children_sidebar or len(children) != 1:
            style["padding"] = "12px"

    def set_path(index):
        path = paths[index]
        location.pathname = path

    if (tabs_element is None) and routes and navigation and (len(routes) > 1):
        with solara.lab.Tabs(value=index, on_value=set_path, align="center") as tabs_element:
            for route in routes:
                name = route.path if route.path != "/" else "Home"
                solara.lab.Tab(name)
        # with v.Tabs(v_model=index, on_v_model=set_path, centered=True) as tabs:
        #     for route in routes:
        #         name = route.path if route.path != "/" else "Home"
        #         v.Tab(children=[name])
    if tabs_element is not None and navigation:
        v_slots = [{"name": "extension", "children": tabs_element}]
    if embedded_mode and not fullscreen:
        # this version doesn't need to run fullscreen
        # also ideal in jupyter notebooks
        with v.Html(tag="div") as main:
            if show_app_bar or use_drawer:
                if IPYVUETIFY_V3:
                    # Embedded toolbars stay in the notebook flow and have no app layout parent.
                    app_bar = v.Toolbar(color=color, theme="dark" if toolbar_dark else None, v_slots=v_slots)
                else:
                    app_bar = v.AppBar(color=color, dark=toolbar_dark, v_slots=v_slots)
                with app_bar:
                    if use_drawer:
                        if IPYVUETIFY_V3:
                            icon = v.AppBarNavIcon(children=[v.Icon(children=["mdi-menu"])], v_bind="x.props")  # type: ignore[call-arg]
                            menu = v.Menu(
                                location="bottom end",
                                offset="8",
                                v_slots=[{"name": "activator", "variable": "x", "children": [icon]}],
                                close_on_content_click=False,
                            )
                        else:
                            icon = AppIcon(sidebar_open, on_click=lambda: set_sidebar_open(not sidebar_open), v_on="x.on")
                            menu = v.Menu(
                                offset_y=True,
                                nudge_left="50px",
                                left=True,
                                v_slots=[{"name": "activator", "variable": "x", "children": [icon]}],
                                close_on_content_click=False,
                            )
                        with menu:
                            pass
                            v.Sheet(children=children_sidebar, style_="padding: 12px; min-width: 400px")
                    if title or children_appbartitle:
                        v.ToolbarTitle(children=children_appbartitle or [title])
                    v.Spacer()
                    for i, child in enumerate(children_appbar):
                        # if the user already provided a key, don't override it
                        if child._key is None:
                            solara.display(child.key(f"app-layout-appbar-user-child-{i}"))
                        else:
                            solara.display(child)
                    solara.Button(icon_name="mdi-fullscreen", on_click=lambda: set_fullscreen(True), icon=True, dark=False)
            with v.Row(no_gutters=False, class_="solara-content-main"):
                v.Col(cols=12, children=children_content)
    else:
        # this limits the height of the app to the height of the screen
        # and further down we use overflow: auto to add scrollbars to the main content
        # the navigation drawer adds it own scrollbars
        # NOTE: while developing this we added overflow: hidden, but this does not seem
        # to be necessary anymore
        with v.Html(tag="div", style_="height: 100vh") as main:
            with solara.HBox():
                if use_drawer:
                    if IPYVUETIFY_V3:
                        drawer = v.NavigationDrawer(
                            # Vuetify 3 reserves Number(width) px for the drawer, so the app bar and
                            # the main content start right of it. "min-content" gives NaN, and then
                            # the drawer covers them. Vue 2 measures the drawer instead.
                            width=400,
                            v_model=sidebar_open,
                            on_v_model=set_sidebar_open,
                            style_="min-width: 400px; max-width: 600px",
                            disable_route_watcher=True,
                            class_="solara-content-main",
                        )
                    else:
                        drawer = v.NavigationDrawer(
                            width="min-content",
                            v_model=sidebar_open,
                            on_v_model=set_sidebar_open,
                            style_="min-width: 400px; max-width: 600px",
                            clipped=True,
                            app=True,
                            disable_route_watcher=True,
                            mobile_break_point="960",
                            class_="solara-content-main",
                        )
                    sidebar_style = "padding: 12px; height: 100%"
                    if IPYVUETIFY_V3:
                        # The Vue 3 drawer does not grow with its content, and the drawer cuts off
                        # what does not fit. A scrollbar keeps wide sidebar content reachable.
                        sidebar_style += "; overflow-x: auto"
                    with drawer:
                        if not show_app_bar:
                            AppIcon(sidebar_open, on_click=lambda: set_sidebar_open(not sidebar_open))
                        v.Html(tag="div", children=children_sidebar, style_=sidebar_style).meta(ref="sidebar-content")
            if show_app_bar:
                # if hide_on_scroll is True, and we have a little bit of scrolling, vuetify seems to act strangely
                # when scrolling (on @mariobuikhuizen/vuetify v2.2.26-rc.0
                if IPYVUETIFY_V3:
                    app_bar = v.AppBar(color=color, theme="dark" if toolbar_dark else None, scroll_behavior=None, v_slots=v_slots)
                else:
                    app_bar = v.AppBar(color=color, dark=toolbar_dark, app=True, clipped_left=True, hide_on_scroll=False, v_slots=v_slots)
                with app_bar.key("app-layout-appbar"):
                    if use_drawer:
                        AppIcon(sidebar_open, on_click=lambda: set_sidebar_open(not sidebar_open))
                    if title or children_appbartitle:
                        v.ToolbarTitle(children=children_appbartitle or [title])
                    v.Spacer()
                    for i, child in enumerate(children_appbar):
                        # if the user already provided a key, don't override it
                        if child._key is None:
                            solara.display(child.key(f"app-layout-appbar-user-child-{i}"))
                        else:
                            solara.display(child)
                    if fullscreen:
                        solara.Button(icon_name="mdi-fullscreen-exit", on_click=lambda: set_fullscreen(False), icon=True, dark=False)
            # in vue2 is was v-content, in vue3 it is v-main
            server_settings = getattr(getattr(getattr(solara, "server", None), "settings", None), "server", None)
            use_plain_main = (
                not use_drawer
                and not show_app_bar
                and not fullscreen
                and server_settings is not None
                and server_settings.frontend_runtime == "lite"
                and server_settings.vuetify_loading == "off"
            )
            if use_plain_main:
                with v.Html(tag="main", class_="v-main solara-content-main", style_="height: 100%;").key("app-layout-content"):
                    solara.Div(style=style, classes=classes, children=children_content)
            else:
                MainComponent = v.Main if solara.util.ipyvuetify_major_version == 3 else v.Content  # type: ignore
                with MainComponent(class_="solara-content-main", style_="height: 100%;").key("app-layout-content"):
                    # make sure the scrollbar does no go under the appbar by adding overflow: auto
                    # to a child of content, because content has padding-top: 64px (set by vuetify)
                    # the padding: 12px is needed for backward compatibility with the previously used
                    # v.Col which has this by default. If we do not use this, a solara.Column will
                    # use a margin: -12px which will make a horizontal scrollbar appear
                    solara.Div(style=style, classes=classes, children=children_content)
        if fullscreen:
            if IPYVUETIFY_V3:
                dialog_element = v.Dialog(v_model=True, children=[], fullscreen=True, scrim=False, persistent=True, no_click_animation=True)
            else:
                dialog_element = v.Dialog(v_model=True, children=[], fullscreen=True, hide_overlay=True, persistent=True, no_click_animation=True)
            with dialog_element as dialog:
                if IPYVUETIFY_V3:
                    # A fullscreen notebook has no surrounding app to provide the layout context.
                    main = v.Layout(children=[main], style_="height: 100vh; width: 100%;")
                v.Sheet(class_="overflow-y-auto overflow-x-auto", children=[main])
                pass
            return dialog
    return main


@solara.component
def _AppLayoutEmbed(children=[], sidebar_open=True, title=None):
    """Forces the embed more for a AppLayout. This is used by default in Jupyter."""
    should_use_embed.provide(True)

    if solara.checks.should_perform_jupyter_check():
        children = [solara.Column(children=children + [solara.checks.JupyterCheck()])]

    def once():
        import solara.server.telemetry

        solara.server.telemetry.jupyter_start()

    solara.use_effect(once, [])
    return AppLayout(children=children, sidebar_open=sidebar_open, title=title)


reacton.core.jupyter_decorator_components.append(_AppLayoutEmbed)
