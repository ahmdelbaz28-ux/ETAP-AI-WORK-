import { render, screen } from "@testing-library/react";
import { extractArcFlashSummary } from "../components/viewer/payload";
import { ResultsCharts } from "../components/viewer/ResultsCharts";
import { isReferenceArcFlash } from "../pages/StudyRun";

/**
 * Owner round 4 — a result of the IEEE 1584-2018 reference path is shown by the incident
 * energy method: no tabular PPE category is derived from the energy, the governing case is.
 */
describe("arc flash reference results in the UI", () => {
  const referencePayload = {
    kind: "arc_flash",
    incident_energy_cal_cm2: 12.704588910133843,
    arc_flash_boundary_mm: 2669,
    working_distance_mm: 609.6,
    ppe_category: null,
    governing_case: "reduced",
    calculation_engine: "arcflash@2a4bd82",
    method: "IEEE 1584-2018 incident energy method (arcflash reference 2a4bd82)",
  };

  it("extracts the reference markers", () => {
    const summary = extractArcFlashSummary({ chart_payload: referencePayload });
    expect(summary?.calculation_engine).toBe("arcflash@2a4bd82");
    expect(summary?.governing_case).toBe("reduced");
    expect(summary?.ppe_category).toBeNull();
  });

  it("shows the governing case and no PPE category", () => {
    render(<ResultsCharts summary={{ chart_payload: referencePayload }} />);
    const card = screen.getByTestId("arc-flash-visual-card");
    expect(card.getAttribute("data-arc-flash-method")).toBe("reference");
    expect(card.textContent).toContain("12.70 cal/cm²");
    expect(card.textContent).toContain("2669 mm");
    expect(card.textContent).toContain("governing case: reduced");
    expect(card.textContent).not.toContain("PPE Cat");
    expect(card.textContent).not.toContain("CAT ");
    expect(card.textContent).toContain("No PPE category is assigned");
  });

  it("keeps the legacy card for a payload without the reference markers", () => {
    render(
      <ResultsCharts
        summary={{
          chart_payload: {
            kind: "arc_flash",
            incident_energy_cal_cm2: 6.4,
            working_distance_mm: 495,
            arc_flash_boundary_mm: 1240,
            ppe_category: "2",
          },
        }}
      />,
    );
    const card = screen.getByTestId("arc-flash-visual-card");
    expect(card.getAttribute("data-arc-flash-method")).toBe("legacy");
    expect(card.textContent).toContain("PPE Cat 2");
  });

  it("recognises a reference study result", () => {
    expect(
      isReferenceArcFlash({
        model_type: "ieee1584_2018_reference",
        calculation_engine: "arcflash@2a4bd82",
      }),
    ).toBe(true);
    expect(isReferenceArcFlash({ model_type: "simplified_empirical" })).toBe(false);
    expect(isReferenceArcFlash({})).toBe(false);
  });
});
