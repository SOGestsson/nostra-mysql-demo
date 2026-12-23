-- Tables the BC import writes, as they are in the bc database (mysqldump --no-data).

CREATE TABLE `items` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `location` text,
  `location_name` text,
  `product_group` bigint DEFAULT NULL,
  `product_group_name` text,
  `vendor_name` text,
  `vendor_address` text,
  `vendor_country` text,
  `price` double DEFAULT NULL,
  `stock_level` decimal(18,2) DEFAULT NULL,
  `stock_value` bigint DEFAULT NULL,
  `qty_on_order` double DEFAULT NULL,
  `internal_orders` double DEFAULT NULL,
  `other_wh_stock_level` double DEFAULT NULL,
  `last_year_usage` double DEFAULT NULL,
  `last_year_usage_cost_value` double DEFAULT NULL,
  `num_move_last_year` bigint DEFAULT NULL,
  `num_move_last_two_years` bigint DEFAULT NULL,
  `num_move_last_three_years` bigint DEFAULT NULL,
  `days_in_stock` double DEFAULT NULL,
  `days_in_stock_order` double DEFAULT NULL,
  `innkaupum_haett` text,
  `organisation` varchar(20) DEFAULT NULL,
  `item_number` text,
  `description` text,
  `del_time` bigint DEFAULT NULL,
  `purchasing_method` text,
  `min` float DEFAULT NULL,
  `max` float DEFAULT NULL,
  `buy_freq` double DEFAULT NULL,
  `purchase_suggestion` double DEFAULT NULL,
  `service_level` double DEFAULT '0.95',
  `purch_sugg_creation_date` date DEFAULT NULL,
  `moq` decimal(18,4) DEFAULT NULL,
  `order_multiple` decimal(18,4) DEFAULT NULL,
  `safety_stock` decimal(18,4) DEFAULT NULL,
  `item_type` varchar(16) DEFAULT NULL,
  `forecasting_method` varchar(16) DEFAULT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `item_histories` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `item_id` bigint DEFAULT NULL,
  `consumption_date` date DEFAULT NULL,
  `qty` bigint DEFAULT NULL,
  `stock_level` decimal(18,2) DEFAULT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `on_order` (
  `id` int NOT NULL AUTO_INCREMENT,
  `item_id` bigint DEFAULT NULL,
  `item_number` text,
  `warehouse_name` text,
  `est_deliv_qty` double DEFAULT NULL,
  `est_deliv_date` date DEFAULT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `stock_history` (
  `id` int NOT NULL AUTO_INCREMENT,
  `item_id` int NOT NULL,
  `stock_date` date NOT NULL,
  `stock_qty` decimal(18,4) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_stock_history_item_date` (`item_id`,`stock_date`),
  KEY `idx_stock_history_item` (`item_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE `bc_app_dev_items` (
  `item_id` int NOT NULL,
  `organisation` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `pick_rank` int DEFAULT NULL,
  `ref_year` int DEFAULT NULL,
  `pick_rule` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `org_latest_date` date DEFAULT NULL,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`item_id`),
  KEY `idx_bc_app_dev_org` (`organisation`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
