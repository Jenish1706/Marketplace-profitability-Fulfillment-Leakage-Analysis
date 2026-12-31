-- One row per order in the week it was placed. Every number uses only events dated before as_of.
CREATE OR REPLACE TABLE weeks AS
SELECT unnest(generate_series(DATE '2017-03-06', DATE '2018-08-27', INTERVAL 7 DAY))::DATE AS as_of;

CREATE OR REPLACE TABLE recent AS          -- the last 60 days, seen from each week
SELECT w.as_of, o.*,
       CASE WHEN handed_date    < w.as_of THEN least(greatest(handed_date - placed_date, 0), 60) END AS handling_days,
       CASE WHEN delivered_date < w.as_of AND handed_date < w.as_of THEN least(greatest(delivered_date - handed_date, 0), 220) END AS travel_days
FROM weeks w JOIN orders o ON o.placed_date >= w.as_of - 60 AND o.placed_date < w.as_of;

CREATE OR REPLACE TABLE handling AS        -- seller, else seller state, else country
SELECT as_of, seller_id, seller_state, count(handling_days) AS n, quantile_disc(handling_days, 0.5) AS days
FROM recent GROUP BY GROUPING SETS ((as_of, seller_id), (as_of, seller_state), (as_of));

CREATE OR REPLACE TABLE travel AS          -- route, else customer state, else country
SELECT as_of, seller_state, customer_state, count(travel_days) AS n, quantile_disc(travel_days, 0.5) AS days
FROM recent GROUP BY GROUPING SETS ((as_of, seller_state, customer_state), (as_of, customer_state), (as_of));

CREATE OR REPLACE TABLE weekly_features AS
SELECT w.as_of, o.*,
       CASE WHEN h1.n >= 10 THEN h1.days WHEN h2.n >= 30 THEN h2.days ELSE h3.days END AS usual_handling_days,
       CASE WHEN t1.n >= 30 THEN t1.days WHEN t2.n >= 30 THEN t2.days ELSE t3.days END AS usual_travel_days,
       CASE WHEN h1.n >= 10 THEN 'seller' WHEN h2.n >= 30 THEN 'seller state' ELSE 'country' END AS handling_level,
       CASE WHEN t1.n >= 30 THEN 'route' WHEN t2.n >= 30 THEN 'customer state' ELSE 'country' END AS travel_level,
       coalesce(h1.n, 0) AS seller_orders, coalesce(t1.n, 0) AS route_orders,
       usual_handling_days + usual_travel_days AS baseline_days
FROM weeks w
JOIN orders o ON o.placed_date >= w.as_of AND o.placed_date < w.as_of + 7
LEFT JOIN handling h1 ON h1.as_of = w.as_of AND h1.seller_id = o.seller_id
LEFT JOIN handling h2 ON h2.as_of = w.as_of AND h2.seller_state = o.seller_state AND h2.seller_id IS NULL
LEFT JOIN handling h3 ON h3.as_of = w.as_of AND h3.seller_state IS NULL AND h3.seller_id IS NULL
LEFT JOIN travel t1 ON t1.as_of = w.as_of AND t1.seller_state = o.seller_state AND t1.customer_state = o.customer_state
LEFT JOIN travel t2 ON t2.as_of = w.as_of AND t2.customer_state = o.customer_state AND t2.seller_state IS NULL
LEFT JOIN travel t3 ON t3.as_of = w.as_of AND t3.customer_state IS NULL AND t3.seller_state IS NULL;
