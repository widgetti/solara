import types

import solara


def test_column_style_accepts_str_dict_and_mapping():
    # Column's style is typed as a Mapping, so that a dict[str, str] passes a type
    # checker; any Mapping must also work at runtime, not only a dict
    for style in ["padding: 4px", {"padding": "4px"}, types.MappingProxyType({"padding": "4px"})]:
        box, rc = solara.render_fixed(solara.Column(style=style), handle_error=False)
        assert "padding" in box.style_
        assert "4px" in box.style_
        rc.close()
