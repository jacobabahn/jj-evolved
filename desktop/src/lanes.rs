use std::collections::HashMap;

use rune::{Color, El, LineCap, Path, Shape, canvas, color::hex};

use crate::model::Revision;

const STEP: f32 = 17.0;
const PAD: f32 = 14.0;
const STROKE: f32 = 2.0;

// Leave one more column for a new head, even when every track is passing through.
const TRACKS: usize = 7;
const DARK: [&str; TRACKS + 1] = [
    "#55dbbc", "#a0a7ff", "#ffbb62", "#f28dc0", "#67caff", "#b7dd74", "#cc99ff", "#ff927e",
];
const LIGHT: [&str; TRACKS + 1] = [
    "#00836c", "#575ccc", "#b56100", "#bf397a", "#0079b5", "#557f1a", "#8947be", "#bf4939",
];

fn x(column: usize) -> f32 {
    PAD + column as f32 * STEP
}

#[derive(Clone, Debug, Default)]
pub struct Lanes {
    cells: Vec<Cell>,
    last_column: usize,
}

#[derive(Clone, Debug, Default)]
struct Cell {
    node: usize,
    through: [bool; TRACKS],
    incoming: [bool; TRACKS],
    outgoing: [bool; TRACKS],
    omitted: bool,
    working_copy: bool,
    conflict: bool,
}

impl Lanes {
    pub fn new(rows: &[Revision]) -> Self {
        let positions: HashMap<_, _> = rows
            .iter()
            .enumerate()
            .map(|(i, row)| (row.commit_id.as_str(), i))
            .collect();
        let mut cells = Vec::with_capacity(rows.len());
        let mut last_column = 0;
        // Each occupied track leads to one exact parent, never a change ID
        // (which can be shared by divergent revisions).
        let mut targets = [None; TRACKS];
        for (i, row) in rows.iter().enumerate() {
            let node = targets
                .iter()
                .position(|&target| target == Some(i))
                .or_else(|| targets.iter().position(Option::is_none))
                .unwrap_or(TRACKS);
            last_column = last_column.max(node);
            let mut cell = Cell {
                node,
                working_copy: row.working_copy,
                conflict: row.conflict,
                ..Cell::default()
            };
            for (lane, target) in targets.iter_mut().enumerate() {
                if *target == Some(i) {
                    cell.incoming[lane] = true;
                    *target = None;
                } else {
                    cell.through[lane] = target.is_some();
                }
            }
            for parent in &row.parents {
                let Some(&dest) = positions.get(parent.as_str()).filter(|&&dest| dest > i) else {
                    cell.omitted = true;
                    continue;
                };
                // Join an existing track to the same distant parent instead
                // of growing one column per sibling. For the very next row,
                // let the edges meet at the node itself if there's room.
                let free = targets.iter().position(Option::is_none);
                if (dest != i + 1 || free.is_none())
                    && let Some(shared) = targets.iter().position(|&t| t == Some(dest))
                {
                    cell.outgoing[shared] = true;
                    continue;
                }
                // Keep the first parent straight. Never clamp an overflowing
                // edge onto an occupied lane: that would invent ancestry.
                let lane = if node < TRACKS && targets[node].is_none() {
                    node
                } else if let Some(free) = free {
                    free
                } else {
                    cell.omitted = true;
                    continue;
                };
                targets[lane] = Some(dest);
                cell.outgoing[lane] = true;
                last_column = last_column.max(lane);
            }
            cells.push(cell);
        }
        Self { cells, last_column }
    }

    pub fn cell(&self, index: usize, height: f32, dark: bool, selected: bool) -> El {
        let shape = self
            .cells
            .get(index)
            .map_or_else(Shape::new, |cell| cell.paint(height, dark, selected));
        canvas(shape)
            .size(x(self.last_column) + PAD, height)
            .shrink_by(0.0)
            .clip_rounded(0.0)
    }
}

impl Cell {
    fn paint(&self, height: f32, dark: bool, selected: bool) -> Shape {
        let bg = if dark {
            hex("#131922").unwrap()
        } else {
            Color::WHITE
        };
        let palette = if dark { DARK } else { LIGHT };
        let color = |lane: usize| hex(palette[lane]).unwrap();
        // Opaque strokes keep the tessellated joins of a curve an even color.
        let ink = |lane| bg.mix(color(lane), if dark { 0.58 } else { 0.74 });
        let cx = x(self.node);
        let cy = height / 2.0;
        let mut shape = Shape::new();
        for (lane, &through) in self.through.iter().enumerate() {
            if through {
                shape = shape.line(
                    [x(lane), 0.0],
                    [x(lane), height],
                    STROKE,
                    LineCap::Butt,
                    ink(lane),
                );
            }
        }
        for (tracks, edge) in [(&self.incoming, 0.0), (&self.outgoing, height)] {
            for (lane, &connected) in tracks.iter().enumerate() {
                if !connected {
                    continue;
                }
                // A shared edge joins the passing stroke inside the cell;
                // only that stroke crosses the seam.
                let dy = cy - edge;
                let start = [
                    x(lane),
                    if self.through[lane] {
                        edge + dy * 0.12
                    } else {
                        edge
                    },
                ];
                if lane == self.node {
                    shape = shape.line(start, [cx, cy], STROKE, LineCap::Butt, ink(lane));
                    continue;
                }
                // Approach both cell boundaries vertically. The short straight
                // lead also keeps the flattened Bézier tangent at the seam.
                let path = Path::new()
                    .move_to(start)
                    .line_to([x(lane), edge + dy * 0.2])
                    .cubic_to(
                        [x(lane), edge + dy * 0.64],
                        [x(lane), edge + dy * 0.78],
                        [cx, cy],
                    );
                // A narrow knockout makes crossings distinct from junctions.
                if self.through[lane.min(self.node) + 1..lane.max(self.node)].contains(&true) {
                    shape = shape.stroke_path(&path, STROKE + 3.0, LineCap::Round, bg);
                }
                shape = shape.stroke_path(&path, STROKE, LineCap::Round, ink(lane));
            }
        }

        let node = color(if self.conflict { 2 } else { self.node });
        if self.omitted {
            // Stop inside this cell. If a real parent continues straight down,
            // angle the stub into the gap alongside it.
            let offset = match self.outgoing.iter().rposition(|&connected| connected) {
                None => 0.0,
                Some(rightmost) if rightmost > self.node => -9.0,
                Some(_) => 9.0,
            };
            let point = |t: f32| [cx + t * offset, cy + t * cy];
            for (a, b, strength) in [(0.52, 0.64, 0.58), (0.81, 0.88, 0.26)] {
                shape = shape.line(
                    point(a),
                    point(b),
                    STROKE,
                    LineCap::Round,
                    bg.mix(node, strength),
                );
            }
        }

        // Equal width, height and diameter give Rune one antialiased disc per layer.
        let disc = |shape: Shape, r: f32, fill| {
            shape.rounded_rect([cx - r, cy - r, 2.0 * r, 2.0 * r], r, fill)
        };
        let radius = if self.working_copy { 8.0 } else { 5.0 };
        if selected && !self.working_copy {
            let outline = if dark {
                Color::WHITE
            } else {
                hex("#1a3046").unwrap()
            };
            shape = disc(shape, radius + 3.0, outline);
        }
        shape = disc(shape, radius + 1.5, bg);
        shape = disc(shape, radius, node);
        if self.working_copy {
            shape = disc(shape, 6.0, bg);
            shape = disc(shape, 4.0, node);
        }
        shape
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rune::shape::Op;

    fn revision(id: &str, parents: &[&str]) -> Revision {
        Revision {
            commit_id: id.into(),
            parents: parents.iter().map(|s| s.to_string()).collect(),
            ..Revision::default()
        }
    }

    // Read the actual painted endpoints, including their color and tangent.
    fn seam(shape: &Shape, y: f32) -> Vec<(f32, Color)> {
        let mut points = Vec::new();
        for op in &shape.ops {
            if let Op::Stroke {
                points: path,
                color,
                width,
                ..
            } = op
                && *width == STROKE
            {
                let end = path.len() - 1;
                for (a, b) in [(0, 1), (end, end - 1)] {
                    if path[a][1] == y {
                        assert_eq!(path[a][0], path[b][0], "not vertical at seam");
                        points.push((path[a][0], *color));
                    }
                }
            }
        }
        points.sort_by(|a, b| a.0.total_cmp(&b.0));
        points
    }

    #[test]
    fn diamond_splits_and_rejoins_only_at_the_shared_parent() {
        let lanes = Lanes::new(&[
            revision("merge", &["a", "b"]),
            revision("a", &["base"]),
            revision("b", &["base"]),
            revision("base", &[]),
        ]);
        let nodes: Vec<_> = lanes.cells.iter().map(|c| c.node).collect();
        assert_eq!(nodes, [0, 0, 1, 0]);
        for height in [44.0, 52.0] {
            for dark in [false, true] {
                let mut previous = Vec::new();
                for (i, cell) in lanes.cells.iter().enumerate() {
                    let shape = cell.paint(height, dark, i == 1);
                    assert_eq!(seam(&shape, 0.0), previous);
                    previous = seam(&shape, height);
                    assert_eq!(previous.len(), if i == 3 { 0 } else { 2 });
                }
            }
        }
    }

    #[test]
    fn filtered_head_ends_locally_without_interrupting_an_unrelated_edge() {
        let mut filtered = revision("b", &["missing"]);
        filtered.working_copy = true;
        let mut unrelated = revision("c", &[]);
        unrelated.change_id = "missing".into();
        let lanes = Lanes::new(&[
            revision("a", &["d"]),
            filtered,
            unrelated,
            revision("d", &[]),
        ]);
        let head = &lanes.cells[1];
        assert_eq!(head.node, 1);
        assert!(head.omitted);
        assert!(!lanes.cells[2].omitted);
        assert_eq!(lanes.cells[2].node, 1);
        let shape = head.paint(44.0, true, true);
        let top = seam(&shape, 0.0);
        assert_eq!(top.len(), 1);
        assert_eq!(top[0].0, x(0));
        assert_eq!(seam(&shape, 44.0), top);
    }

    #[test]
    fn many_siblings_share_a_track_without_dropping_edges() {
        let mut rows: Vec<_> = (0..100)
            .map(|i| revision(&i.to_string(), &["root"]))
            .collect();
        rows.push(revision("root", &[]));
        let lanes = Lanes::new(&rows);
        assert_eq!(lanes.last_column, 1);
        let mut previous = Vec::new();
        for cell in &lanes.cells {
            assert!(!cell.omitted);
            let shape = cell.paint(52.0, true, false);
            assert_eq!(seam(&shape, 0.0), previous);
            previous = seam(&shape, 52.0);
        }
    }

    #[test]
    fn crowded_heads_never_place_a_node_on_a_passing_edge() {
        let mut rows: Vec<_> = (0..100)
            .map(|i| revision(&i.to_string(), &[&format!("parent-{i}")]))
            .collect();
        rows.extend((0..100).map(|i| revision(&format!("parent-{i}"), &[])));
        let lanes = Lanes::new(&rows);
        assert!(x(lanes.last_column) + PAD < 160.0);
        for cell in &lanes.cells[..100] {
            assert!(!cell.through.get(cell.node).copied().unwrap_or(false));
            assert_eq!(cell.omitted, !cell.outgoing.contains(&true));
            cell.paint(52.0, true, false);
        }
    }
}
