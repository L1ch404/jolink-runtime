package io.jolink.maven;

import org.codehaus.plexus.component.configurator.expression.ExpressionEvaluator;
import org.codehaus.plexus.configuration.PlexusConfiguration;
import org.codehaus.plexus.util.xml.Xpp3Dom;

/** Resolve a Mojo parameter as Plexus does: evaluate its value, then its default if null. */
final class MojoParameters {
    static Object value(Xpp3Dom parameter, ExpressionEvaluator evaluator) throws Exception {
        return parameter == null ? null : value(parameter.getValue(), parameter.getAttribute("default-value"), evaluator);
    }

    static Object value(PlexusConfiguration parameter, ExpressionEvaluator evaluator) throws Exception {
        return parameter == null ? null : value(parameter.getValue(), parameter.getAttribute("default-value"), evaluator);
    }

    private static Object value(String expression, String fallback, ExpressionEvaluator evaluator) throws Exception {
        Object resolved = expression == null ? null : evaluator.evaluate(expression);
        return resolved == null && fallback != null ? evaluator.evaluate(fallback) : resolved;
    }
}
