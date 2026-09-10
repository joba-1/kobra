// Massversatz-Kalibrierung: konzentrische Ringe in zwei Plattenpositionen.
//
// Zweck: trennen, ob der Versatz gedruckter Masse konstant (mm) oder
// proportional (%) ist. Bei 10 mm Bohrung sagen die beiden Modelle 9.57 bzw.
// 9.95 voraus - das entscheidet der Messschieber. Bei 70 mm sagen sie
// dasselbe; dieser Punkt schliesst an frueher gemessene Ringe an.
//
// Zwei identische Saetze diagonal auf der Platte: liefert nebenbei
// Wiederholbarkeit und Ortsabhaengigkeit.
//
// Koordinaten sind ABSOLUTE Plattenkoordinaten -> mit --no-arrange schneiden.
$fn = 360;

bohrungen = [10, 20, 40, 70];
wand      = 2.0;
hoehe     = 5.0;
plaetze   = [[75, 75], [175, 175]];   // vorn links, hinten rechts

module satz() {
    for (d = bohrungen)
        difference() {
            cylinder(h = hoehe, d = d + 2*wand);
            translate([0, 0, -1]) cylinder(h = hoehe + 2, d = d);
        }
}

for (p = plaetze) translate([p[0], p[1], 0]) satz();
