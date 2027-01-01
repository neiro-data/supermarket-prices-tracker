-- English category slugs. Ids are kept, so products and rules stay linked; `ptrack init` then
-- refreshes the names from categories.toml. A slug that is already taken is left unchanged.
CREATE TEMPORARY TABLE slug_map (old_slug TEXT PRIMARY KEY, new_slug TEXT NOT NULL);

INSERT INTO slug_map (old_slug, new_slug) VALUES
    ('obst-gemuese', 'fruit-vegetables'),
    ('obst', 'fruits'),
    ('gemuese', 'vegetables'),
    ('salat-kraeuter', 'salad-herbs'),
    ('molkerei-eier', 'dairy-eggs'),
    ('milch', 'milk'),
    ('joghurt-quark', 'yogurt'),
    ('kaese', 'cheese'),
    ('sahne', 'cream'),
    ('eier', 'eggs'),
    ('fleisch-fisch', 'meat-fish'),
    ('fleisch', 'meat'),
    ('gefluegel', 'poultry'),
    ('wurst-aufschnitt', 'sausage-cold-cuts'),
    ('fisch-meeresfruechte', 'fish-seafood'),
    ('brot-backwaren', 'bread-bakery'),
    ('brot', 'bread-big'),
    ('broetchen', 'bread-small'),
    ('kuchen-gebaeck', 'cakes-pastries'),
    ('vorrat', 'pantry'),
    ('nudeln-reis', 'pasta-rice'),
    ('mehl-backzutaten', 'flour-baking'),
    ('konserven', 'canned-goods'),
    ('saucen-gewuerze', 'sauces-spices'),
    ('oel-essig', 'oil-vinegar'),
    ('muesli-cerealien', 'cereals'),
    ('aufstriche', 'spreads'),
    ('tiefkuehl', 'frozen'),
    ('tk-gemuese-obst', 'frozen-vegetables-fruit'),
    ('tk-fertiggerichte', 'frozen-meals'),
    ('eis', 'ice-cream'),
    ('snacks-suesses', 'snacks-sweets'),
    ('schokolade-suesswaren', 'chocolate-candy'),
    ('kekse', 'biscuits'),
    ('chips-nuesse', 'snack'),
    ('getraenke', 'beverages'),
    ('wasser', 'water'),
    ('saefte', 'juices'),
    ('softdrinks', 'soft-drinks'),
    ('kaffee-tee', 'coffee-tea'),
    ('bier', 'beer'),
    ('wein-spirituosen', 'wine-spirits'),
    ('drogerie', 'drugstore'),
    ('koerperpflege', 'personal-care'),
    ('mundhygiene', 'oral-care'),
    ('kosmetik', 'cosmetics'),
    ('gesundheit', 'health'),
    ('haushalt', 'household'),
    ('reinigung', 'cleaning'),
    ('waschmittel', 'laundry'),
    ('papierwaren', 'household-goods'),
    ('tier', 'pet-supplies'),
    ('tierfutter', 'pet-food'),
    ('sonstiges', 'other'),
    ('pfand', 'deposit'),
    ('sonstiges-rest', 'other-misc');

UPDATE category
SET slug = (SELECT m.new_slug FROM slug_map AS m WHERE m.old_slug = category.slug)
WHERE
    slug IN (SELECT m.old_slug FROM slug_map AS m)
    AND NOT EXISTS (
        SELECT 1
        FROM slug_map AS m
        INNER JOIN category AS c ON c.slug = m.new_slug
        WHERE m.old_slug = category.slug
    );

DROP TABLE slug_map;

-- Potatoes & onions are part of vegetables.
UPDATE canonical_product
SET category_id = (SELECT id FROM category WHERE slug = 'vegetables')
WHERE
    category_id = (SELECT id FROM category WHERE slug = 'kartoffeln-zwiebeln')
    AND EXISTS (SELECT 1 FROM category WHERE slug = 'vegetables');

UPDATE chain_product
SET category_id = (SELECT id FROM category WHERE slug = 'vegetables')
WHERE
    category_id = (SELECT id FROM category WHERE slug = 'kartoffeln-zwiebeln')
    AND EXISTS (SELECT 1 FROM category WHERE slug = 'vegetables');

UPDATE alias_rule
SET category_id = (SELECT id FROM category WHERE slug = 'vegetables')
WHERE
    category_id = (SELECT id FROM category WHERE slug = 'kartoffeln-zwiebeln')
    AND EXISTS (SELECT 1 FROM category WHERE slug = 'vegetables');

DELETE FROM category
WHERE
    slug = 'kartoffeln-zwiebeln'
    AND EXISTS (SELECT 1 FROM category AS c WHERE c.slug = 'vegetables');
