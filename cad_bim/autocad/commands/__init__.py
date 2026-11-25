"""cad_bim/autocad/commands — Priority 1 & 2 AutoCAD command handlers."""

from cad_bim.autocad.commands.annotation import (
    execute_draw_dimension,
    execute_draw_hatch,
    execute_draw_leader,
    execute_draw_mtext,
    execute_draw_text,
)
from cad_bim.autocad.commands.basic_geometry import (
    execute_draw_arc,
    execute_draw_circle,
    execute_draw_ellipse,
    execute_draw_line,
    execute_draw_polyline,
)
from cad_bim.autocad.commands.blocks import (
    execute_get_block_attributes,
    execute_insert_block,
)
from cad_bim.autocad.commands.document import (
    execute_close_document,
    execute_open_document,
    execute_plot_pdf,
    execute_save,
    execute_save_as,
    execute_send_command,
    execute_undo_group,
    execute_zoom_extents,
)
from cad_bim.autocad.commands.layers import (
    ensure_standard_electrical_layers,
    execute_create_layer,
    execute_set_active_layer,
)
from cad_bim.autocad.commands.modify import execute_delete_entity, execute_modify_entity
from cad_bim.autocad.commands.query import execute_get_entity_info, execute_query_elements

__all__ = [
    "ensure_standard_electrical_layers",
    "execute_close_document",
    "execute_create_layer",
    "execute_delete_entity",
    "execute_draw_arc",
    "execute_draw_circle",
    "execute_draw_dimension",
    "execute_draw_ellipse",
    "execute_draw_hatch",
    "execute_draw_leader",
    "execute_draw_line",
    "execute_draw_mtext",
    "execute_draw_polyline",
    "execute_draw_text",
    "execute_get_block_attributes",
    "execute_get_entity_info",
    "execute_insert_block",
    "execute_modify_entity",
    "execute_open_document",
    "execute_plot_pdf",
    "execute_query_elements",
    "execute_save",
    "execute_save_as",
    "execute_send_command",
    "execute_set_active_layer",
    "execute_undo_group",
    "execute_zoom_extents",
]
