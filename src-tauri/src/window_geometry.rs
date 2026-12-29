//! SS-092: deciding how big a window may be, and where it may sit.
//!
//! Two bugs came from the same habit of choosing geometry without ever asking
//! the display how much room there is. The console window was created from a
//! hard-coded 1920x1080 in `tauri.conf.json`, so on any smaller screen it
//! opened larger than the display and had to be dragged back every launch; and
//! the projector output was created from the monitor's *physical* bounds passed
//! into window options that are read as *logical*, which on a 2x display asks
//! for a window twice the size of the screen.
//!
//! Everything here is therefore in logical units — the units every window API
//! actually takes — and every result is clamped to a monitor's work area, which
//! is the display minus the menu bar, the Dock or the taskbar. Monitors are
//! reported in physical pixels on every platform, so [`MonitorWorkArea`] is the
//! one place the conversion happens and the rest of the module never sees a
//! physical pixel. That is deliberate: the maths must not be tuned to one
//! platform's idea of DPI, because macOS and Windows disagree about it and a
//! fix shaped around Retina would not transfer.

/// A rectangle in logical units.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct LogicalRect {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

/// A monitor's usable area, as Tauri reports it: physical pixels plus the scale
/// factor that turns them into logical units.
#[derive(Clone, Copy, Debug)]
pub struct MonitorWorkArea {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
    pub scale_factor: f64,
}

/// Window geometry remembered between runs. Stored in logical units on purpose:
/// a display whose scale changes keeps roughly the same logical size, so the
/// window comes back the size the operator made it rather than half or twice
/// that. It is still validated on restore, because the logical work area itself
/// changes when a Mac switches to "More Space" or a monitor is swapped.
#[derive(Clone, Copy, Debug, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct SavedGeometry {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

/// Below this the console is unusable, so a window is never shrunk past it —
/// unless the work area itself is smaller, in which case the display wins and
/// the window fills what there is.
const MIN_WIDTH: f64 = 960.0;
const MIN_HEIGHT: f64 = 600.0;

impl MonitorWorkArea {
    /// The work area in logical units. A scale factor of zero or less would
    /// come from a monitor Tauri could not describe; treating it as 1.0 keeps a
    /// bad reading from producing an infinite or negative window.
    pub fn logical(&self) -> LogicalRect {
        let scale = if self.scale_factor > 0.0 { self.scale_factor } else { 1.0 };
        LogicalRect {
            x: f64::from(self.x) / scale,
            y: f64::from(self.y) / scale,
            width: f64::from(self.width) / scale,
            height: f64::from(self.height) / scale,
        }
    }

    fn contains_point(&self, x: f64, y: f64) -> bool {
        let area = self.logical();
        x >= area.x && y >= area.y && x < area.x + area.width && y < area.y + area.height
    }
}

/// The largest the preferred size may be on this monitor, centred in its work
/// area. Never larger than the work area, in either direction, at any scale.
pub fn fit_within(monitor: &MonitorWorkArea, preferred_width: f64, preferred_height: f64) -> LogicalRect {
    let area = monitor.logical();
    let width = preferred_width.max(MIN_WIDTH).min(area.width);
    let height = preferred_height.max(MIN_HEIGHT).min(area.height);
    LogicalRect {
        x: area.x + ((area.width - width) / 2.0).max(0.0),
        y: area.y + ((area.height - height) / 2.0).max(0.0),
        width,
        height,
    }
}

/// Pull a rectangle back inside a monitor's work area, shrinking it first if it
/// does not fit at all. Used on restore, where the saved size may be larger than
/// the display it is coming back to.
fn clamp_into(monitor: &MonitorWorkArea, rect: LogicalRect) -> LogicalRect {
    let area = monitor.logical();
    let width = rect.width.min(area.width).max(MIN_WIDTH.min(area.width));
    let height = rect.height.min(area.height).max(MIN_HEIGHT.min(area.height));
    let max_x = area.x + area.width - width;
    let max_y = area.y + area.height - height;
    LogicalRect {
        x: rect.x.clamp(area.x.min(max_x), max_x.max(area.x)),
        y: rect.y.clamp(area.y.min(max_y), max_y.max(area.y)),
        width,
        height,
    }
}

/// Where the window should open: the remembered geometry when it still fits a
/// connected monitor, otherwise the preferred size on the primary one.
///
/// "Still fits" is judged by the window's own centre, not its origin — a window
/// the operator left hanging slightly off the right edge should come back to the
/// monitor it was on, not be treated as homeless. If the monitor it was on is
/// gone, or has shrunk, or is scaled differently enough that the geometry no
/// longer sits inside it, the saved values are not restored blindly: the window
/// is clamped into the monitor that now holds its centre, or dropped onto the
/// primary display at the preferred size.
pub fn restore_or_fit(
    saved: Option<SavedGeometry>,
    monitors: &[MonitorWorkArea],
    primary: Option<&MonitorWorkArea>,
    preferred_width: f64,
    preferred_height: f64,
) -> LogicalRect {
    let fallback = || {
        let monitor = primary.or_else(|| monitors.first());
        match monitor {
            Some(monitor) => fit_within(monitor, preferred_width, preferred_height),
            // No monitor was reported at all. Nothing can be clamped against,
            // so ask for the preferred size at the origin and let the window
            // manager place it; this is better than refusing to open a window.
            None => LogicalRect { x: 0.0, y: 0.0, width: preferred_width, height: preferred_height },
        }
    };

    let Some(saved) = saved else { return fallback() };
    if !(saved.width.is_finite() && saved.height.is_finite() && saved.x.is_finite() && saved.y.is_finite()) {
        return fallback();
    }
    if saved.width <= 0.0 || saved.height <= 0.0 {
        return fallback();
    }

    let centre_x = saved.x + saved.width / 2.0;
    let centre_y = saved.y + saved.height / 2.0;
    let home = monitors.iter().find(|monitor| monitor.contains_point(centre_x, centre_y));
    match home {
        Some(monitor) => clamp_into(
            monitor,
            LogicalRect { x: saved.x, y: saved.y, width: saved.width, height: saved.height },
        ),
        None => fallback(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn monitor(x: i32, y: i32, width: u32, height: u32, scale_factor: f64) -> MonitorWorkArea {
        MonitorWorkArea { x, y, width, height, scale_factor }
    }

    /// The display this was reported on: a 1680x1050 logical screen, which the
    /// 1920x1080 default overflows in both directions.
    fn retina_1680() -> MonitorWorkArea {
        monitor(0, 50, 3360, 2050, 2.0)
    }

    #[test]
    fn a_large_display_keeps_the_preferred_size() {
        let fitted = fit_within(&monitor(0, 0, 2560, 1440, 1.0), 1920.0, 1080.0);
        assert_eq!(fitted.width, 1920.0);
        assert_eq!(fitted.height, 1080.0);
        assert_eq!(fitted.x, 320.0);
        assert_eq!(fitted.y, 180.0);
    }

    #[test]
    fn a_display_smaller_than_the_default_clamps_both_axes() {
        let fitted = fit_within(&monitor(0, 0, 1366, 768, 1.0), 1920.0, 1080.0);
        assert_eq!(fitted.width, 1366.0);
        assert_eq!(fitted.height, 768.0);
        assert_eq!(fitted.x, 0.0);
        assert_eq!(fitted.y, 0.0);
    }

    #[test]
    fn a_scaled_display_is_measured_in_logical_units() {
        // 3360x2050 physical at 2x is 1680x1025 logical, so the 1920x1080
        // default must come back smaller even though the physical pixel count
        // is far larger than the request.
        let fitted = fit_within(&retina_1680(), 1920.0, 1080.0);
        assert_eq!(fitted.width, 1680.0);
        assert_eq!(fitted.height, 1025.0);
        assert_eq!(fitted.y, 25.0);
    }

    #[test]
    fn a_window_never_exceeds_the_work_area_at_any_scale() {
        for scale in [1.0, 1.25, 1.5, 1.75, 2.0, 3.0] {
            for (width, height) in [(1366u32, 768u32), (1920, 1080), (2560, 1440), (3840, 2160)] {
                let monitor = monitor(0, 0, width, height, scale);
                let area = monitor.logical();
                let fitted = fit_within(&monitor, 1920.0, 1080.0);
                assert!(fitted.width <= area.width, "width {} > {}", fitted.width, area.width);
                assert!(fitted.height <= area.height, "height {} > {}", fitted.height, area.height);
                assert!(fitted.x >= area.x);
                assert!(fitted.y >= area.y);
                assert!(fitted.x + fitted.width <= area.x + area.width + f64::EPSILON);
                assert!(fitted.y + fitted.height <= area.y + area.height + f64::EPSILON);
            }
        }
    }

    #[test]
    fn a_scale_factor_of_zero_does_not_produce_an_infinite_window() {
        let fitted = fit_within(&monitor(0, 0, 1440, 900, 0.0), 1920.0, 1080.0);
        assert_eq!(fitted.width, 1440.0);
        assert_eq!(fitted.height, 900.0);
    }

    #[test]
    fn saved_geometry_that_still_fits_is_restored_as_it_was() {
        let monitors = [monitor(0, 0, 2560, 1440, 1.0)];
        let saved = SavedGeometry { x: 100.0, y: 80.0, width: 1400.0, height: 900.0 };
        let restored = restore_or_fit(Some(saved), &monitors, monitors.first(), 1920.0, 1080.0);
        assert_eq!(restored, LogicalRect { x: 100.0, y: 80.0, width: 1400.0, height: 900.0 });
    }

    #[test]
    fn saved_geometry_on_a_monitor_that_is_gone_falls_back_to_the_primary() {
        // Saved on a second monitor to the right that is no longer connected.
        let monitors = [monitor(0, 0, 1440, 900, 1.0)];
        let saved = SavedGeometry { x: 2000.0, y: 100.0, width: 1600.0, height: 1000.0 };
        let restored = restore_or_fit(Some(saved), &monitors, monitors.first(), 1920.0, 1080.0);
        assert_eq!(restored, fit_within(&monitors[0], 1920.0, 1080.0));
        assert!(restored.width <= 1440.0 && restored.height <= 900.0);
    }

    #[test]
    fn saved_geometry_larger_than_the_display_it_returns_to_is_shrunk() {
        // The same window coming back to a display that is now scaled up, so
        // the logical work area has shrunk under it.
        let monitors = [monitor(0, 0, 3360, 2100, 2.0)];
        let saved = SavedGeometry { x: 20.0, y: 20.0, width: 1900.0, height: 1200.0 };
        let restored = restore_or_fit(Some(saved), &monitors, monitors.first(), 1920.0, 1080.0);
        assert_eq!(restored.width, 1680.0);
        assert_eq!(restored.height, 1050.0);
        assert_eq!(restored.x, 0.0);
        assert_eq!(restored.y, 0.0);
    }

    #[test]
    fn a_window_hanging_off_an_edge_is_pulled_back_onto_its_own_monitor() {
        let monitors = [monitor(0, 0, 1920, 1080, 1.0)];
        // Centre still on the display, bottom-right corner over the edge.
        let saved = SavedGeometry { x: 1300.0, y: 500.0, width: 1000.0, height: 700.0 };
        let restored = restore_or_fit(Some(saved), &monitors, monitors.first(), 1920.0, 1080.0);
        assert_eq!(restored.width, 1000.0);
        assert_eq!(restored.height, 700.0);
        assert_eq!(restored.x, 920.0);
        assert_eq!(restored.y, 380.0);
    }

    #[test]
    fn a_window_mostly_off_the_display_is_treated_as_homeless() {
        // More than half off the right edge: the operator cannot have meant to
        // leave it there, and on the next launch there may be no monitor there
        // at all, so it is placed afresh rather than nudged.
        let monitors = [monitor(0, 0, 1920, 1080, 1.0)];
        let saved = SavedGeometry { x: 1700.0, y: 900.0, width: 1000.0, height: 700.0 };
        let restored = restore_or_fit(Some(saved), &monitors, monitors.first(), 1920.0, 1080.0);
        assert_eq!(restored, fit_within(&monitors[0], 1920.0, 1080.0));
    }

    #[test]
    fn a_second_monitor_keeps_its_own_origin() {
        let monitors = [
            monitor(0, 0, 1920, 1080, 1.0),
            monitor(1920, 0, 2560, 1440, 1.0),
        ];
        let saved = SavedGeometry { x: 2100.0, y: 120.0, width: 1600.0, height: 1000.0 };
        let restored = restore_or_fit(Some(saved), &monitors, monitors.first(), 1920.0, 1080.0);
        assert_eq!(restored, LogicalRect { x: 2100.0, y: 120.0, width: 1600.0, height: 1000.0 });
    }

    #[test]
    fn nonsense_saved_values_fall_back_rather_than_being_trusted() {
        let monitors = [monitor(0, 0, 1920, 1080, 1.0)];
        let expected = fit_within(&monitors[0], 1920.0, 1080.0);
        for saved in [
            SavedGeometry { x: 0.0, y: 0.0, width: 0.0, height: 800.0 },
            SavedGeometry { x: 0.0, y: 0.0, width: -1200.0, height: 800.0 },
            SavedGeometry { x: f64::NAN, y: 0.0, width: 1200.0, height: 800.0 },
            SavedGeometry { x: 0.0, y: 0.0, width: f64::INFINITY, height: 800.0 },
        ] {
            assert_eq!(restore_or_fit(Some(saved), &monitors, monitors.first(), 1920.0, 1080.0), expected);
        }
    }

    #[test]
    fn no_monitors_at_all_still_yields_a_window() {
        let restored = restore_or_fit(None, &[], None, 1920.0, 1080.0);
        assert_eq!(restored.width, 1920.0);
        assert_eq!(restored.height, 1080.0);
    }
}
