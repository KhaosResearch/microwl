import java.io.File;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;

import org.semanticweb.owlapi.apibinding.OWLManager;
import org.semanticweb.owlapi.model.OWLDataProperty;
import org.semanticweb.owlapi.model.OWLLiteral;
import org.semanticweb.owlapi.model.OWLNamedIndividual;
import org.semanticweb.owlapi.model.OWLObjectProperty;
import org.semanticweb.owlapi.model.OWLOntology;
import org.semanticweb.owlapi.model.OWLOntologyManager;
import org.semanticweb.owlapi.reasoner.InferenceType;

import com.clarkparsia.pellet.owlapiv3.PelletReasoner;
import com.clarkparsia.pellet.owlapiv3.PelletReasonerFactory;

/**
 * Validates every RDF/XML file of a directory with Pellet (TBox, SWRL rules, and ABox of one
 * configuration), repeatedly, inside one Java virtual machine, through the OWL API. For every file it
 * checks consistency, realizes the ABox, and queries the values of every object and data property of
 * every individual, the work that the Pellet command used by Owlready2 performs.
 * Usage: java -cp <pellet classpath>:. WarmPellet <dir> <warm-up passes> <measured passes>
 * Prints one line per measured run: file name, milliseconds, and the inferred violatesConstraint values.
 */
public class WarmPellet {
    static final String MW = "http://www.khaos.uma.es/microwl/";

    public static void main(String[] args) throws Exception {
        File[] files = new File(args[0]).listFiles((d, n) -> n.endsWith(".owl"));
        Arrays.sort(files);
        int warm = Integer.parseInt(args[1]), passes = Integer.parseInt(args[2]);
        List<String> lines = new ArrayList<>();
        for (int pass = 0; pass < warm + passes; pass++) {
            for (File f : files) {
                long t0 = System.nanoTime();
                OWLOntologyManager m = OWLManager.createOWLOntologyManager();
                OWLOntology o = m.loadOntologyFromOntologyDocument(f);
                PelletReasoner r = PelletReasonerFactory.getInstance().createNonBufferingReasoner(o);
                r.isConsistent();
                r.precomputeInferences(InferenceType.CLASS_HIERARCHY, InferenceType.CLASS_ASSERTIONS);
                Set<String> violations = new TreeSet<>();
                for (OWLNamedIndividual i : o.getIndividualsInSignature()) {
                    for (OWLObjectProperty p : o.getObjectPropertiesInSignature()) {
                        r.getObjectPropertyValues(i, p);
                    }
                    for (OWLDataProperty p : o.getDataPropertiesInSignature()) {
                        Set<OWLLiteral> vals = r.getDataPropertyValues(i, p);
                        if (p.getIRI().toString().equals(MW + "violatesConstraint")) {
                            for (OWLLiteral v : vals) {
                                violations.add(i.getIRI().getFragment() + ":" + v.getLiteral());
                            }
                        }
                    }
                }
                r.dispose();
                long t1 = System.nanoTime();
                if (pass >= warm) {
                    lines.add(f.getName() + " " + (t1 - t0) / 1e6 + " " + String.join(",", violations));
                }
            }
        }
        lines.forEach(System.out::println);
    }
}
