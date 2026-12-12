package dev.shortener.workflow;

import static org.junit.jupiter.api.Assertions.*;
import org.junit.jupiter.api.Test;

class RequirementIntakeTest {
    @Test void boundedSyntheticRequestsSelectTheSameSupportedProfile() {
        assertEquals("ambiguous-safer-links", RequirementIntake.normalize(
                "Please make our short links safer for visitors.", "ambiguous-safer-links"));
        assertEquals("ambiguous-safer-links", RequirementIntake.normalize(
                "Improve the safety of our short links!", "ambiguous-safer-links"));
        assertNotEquals(RequirementIntake.sha("Make short links safer"),
                RequirementIntake.sha("Please make our short links safer for visitors."));
    }

    @Test void documentedGreenfieldAndBrownfieldRequestsAreAccepted() {
        assertEquals("greenfield-shortener-core", RequirementIntake.normalize("Build a URL shortening service that accepts valid HTTPS URLs and generates unique shortened links.", "greenfield-shortener-core"));
        assertEquals("brownfield-click-analytics", RequirementIntake.normalize("Add click analytics to existing short links without breaking redirects.", "brownfield-click-analytics"));
        assertThrows(IllegalArgumentException.class, () -> RequirementIntake.normalize("Build a QR generator", "greenfield-shortener-core"));
    }

    @Test void punctuationAdmissionMatchesWorkspace() {
        String green = "Build a URL shortening service that accepts valid HTTPS URLs and generates unique shortened links";
        String brown = "Add click analytics to existing short links without breaking redirects";
        assertEquals("greenfield-shortener-core", RequirementIntake.normalize(green + ".!", "greenfield-shortener-core"));
        assertEquals("brownfield-click-analytics", RequirementIntake.normalize(brown + ".!", "brownfield-click-analytics"));
        assertEquals("greenfield-shortener-core", RequirementIntake.normalize(green + " .", "greenfield-shortener-core"));
        assertEquals("brownfield-click-analytics", RequirementIntake.normalize(brown + " !", "brownfield-click-analytics"));
        assertEquals("ambiguous-safer-links", RequirementIntake.normalize("Make shortened links safer!!", "ambiguous-safer-links"));
        assertEquals("ambiguous-safer-links", RequirementIntake.normalize("Make shortened links safer .", "ambiguous-safer-links"));
    }

    @Test void onlyCompleteParaphrasesUseTheMatchingContract() {
        for (String text : new String[] {
                "Build a URL shortener that generates unique links from valid HTTPS URLs",
                "Could you please create a URL-shortening service that turns valid HTTPS URLs into unique short links?"}) {
            assertProfile(text, "greenfield-shortener-core");
        }
        for (String text : new String[] {
                "Please add click analytics to existing short links without breaking redirects",
                "Track clicks on the existing shortened links, while preserving redirects, please!"}) {
            assertProfile(text, "brownfield-click-analytics");
        }
        for (String text : new String[] {"Please,  make our existing short links safer for visitors!",
                "Could you improve short-link safety?", "Make links safer."}) {
            assertProfile(text, "ambiguous-safer-links");
        }
    }

    private void assertProfile(String text, String expected) {
        for (String profile : new String[] {"greenfield-shortener-core", "brownfield-click-analytics", "ambiguous-safer-links"}) {
            if (expected.equals(profile)) assertEquals(profile, RequirementIntake.normalize(text, profile));
            else assertThrows(IllegalArgumentException.class, () -> RequirementIntake.normalize(text, profile));
            assertThrows(IllegalArgumentException.class, () -> RequirementIntake.normalize(text + " and add login", profile));
        }
    }

    @Test void missingConstraintsAndUnsupportedScopesCannotBeReplayed() {
        for (String text : new String[] {
                "Build a URL shortener that generates links from valid HTTPS URLs",
                "Build a URL shortener that generates unique links from HTTP URLs",
                "Add click analytics to existing short links",
                "Track clicks on existing short links while changing redirects",
                "Build an independent QR code component with PNG output.",
                "Please export click analytics as CSV.", "Set link lifetime to 15 minutes.",
                "Don't make links safer.", "Make short links safer. Disable login!",
                "Make short lin\u212as safer", "Make" + " ".repeat(150) + "links safer"}) {
            for (String profile : new String[] {"greenfield-shortener-core", "brownfield-click-analytics", "ambiguous-safer-links"}) {
                assertThrows(IllegalArgumentException.class, () -> RequirementIntake.normalize(text, profile));
            }
        }
    }

    @Test void unsupportedRequirementsAreRefused() {
        assertThrows(IllegalArgumentException.class, () -> RequirementIntake.normalize(
                "Make short links safer and add login", "ambiguous-safer-links"));
        assertThrows(IllegalArgumentException.class, () -> RequirementIntake.normalize(
                "Make short links safer", "greenfield-shortener-core"));
        assertThrows(IllegalArgumentException.class, () -> RequirementIntake.normalize(
                "Make short links safer\n", "ambiguous-safer-links"));
    }
}
