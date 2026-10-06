"""Language helpers for word-based features (topic labels, shared terms, keyword queries).

Embedding search is multilingual already; only the word-level features need stopwords.
Lists are merged rather than chosen per section: a stopword in any supported language is
never a useful label or shared term. Supported: English (in relate.py) and German.
"""

from __future__ import annotations

import re

# Letters first (any script), then letters/digits/hyphens: keeps "Präsentation" or
# "Größenordnung" whole, unlike an ASCII pattern.
WORD = re.compile(r"[^\W\d_][\w\-]{2,}")

GERMAN = set("""aber alle allem allen aller alles als also am an ander andere anderem anderen
anderer anderes anders auch auf aus bei beide beiden beim bin bis bist bitte da dabei dadurch
dafür dagegen daher dahin damals damit danach daneben dann daran darauf daraus darf darfst darin
darum darunter darüber das dass dasselbe davon davor dazu dein deine deinem deinen deiner deines
dem demselben den denen denn dennoch denselben der deren derer derselbe derselben des deshalb
desselben dessen dich die dies diese dieselbe dieselben diesem diesen dieser dieses dir doch
dort du durch dürfen ebenso ein eine einem einen einer eines einig einige einigem einigen einiger
einiges einmal er es etwa etwas euch euer eure eurem euren eurer eures falls fast für gegen
gewesen habe haben hat hatte hatten hier hin hinter ich ihm ihn ihnen ihr ihre ihrem ihren ihrer
ihres im immer in indem ins ist ja jede jedem jeden jeder jedes jedoch jene jenem jenen jener
jenes jetzt kann kannst kein keine keinem keinen keiner keines können könnte machen man manche
manchem manchen mancher manches mehr mein meine meinem meinen meiner meines mich mir mit muss
musste müssen nach nachdem neben nein nicht nichts noch nun nur ob oben oder ohne sehr sein seine
seinem seinen seiner seines seit selbst sich sie sind so sobald solche solchem solchen solcher
solches soll sollen sollte sondern sonst sowie später statt um und uns unser unsere unserem
unseren unserer unseres unter viel viele vielleicht vom von vor wann war waren warum was weg
weil weiter welche welchem welchen welcher welches wenn wer werde werden wie wieder will wir
wird wirst wo wobei wohl wollen wollte worden wurde wurden während würde würden zu zum zur zwar
zwischen über überhaupt""".split())  # noqa: SIM905 - a word block reads better than a list
