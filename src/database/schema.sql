CREATE TABLE IF NOT EXISTS user_groups (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK(name IN ('USER','MODERATOR','ADMIN'))
);
INSERT OR IGNORE INTO user_groups VALUES (1,'USER'), (2,'MODERATOR'), (3,'ADMIN');
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    hashed_password TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    group_id INTEGER NOT NULL DEFAULT 1 REFERENCES user_groups(id)
);
CREATE TABLE IF NOT EXISTS user_profiles (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id),
    first_name TEXT,
    last_name TEXT,
    avatar TEXT,
    gender TEXT CHECK(gender IN ('MAN','WOMAN')),
    date_of_birth TEXT,
    info TEXT
);
CREATE TABLE IF NOT EXISTS activation_tokens (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id),
    token TEXT NOT NULL UNIQUE,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS password_reset_tokens (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id),
    token TEXT NOT NULL UNIQUE,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS refresh_tokens (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    token TEXT NOT NULL UNIQUE,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS genres (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS stars (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS directors (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS certifications (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS movies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    year INTEGER NOT NULL,
    time INTEGER NOT NULL,
    imdb REAL NOT NULL,
    votes INTEGER NOT NULL,
    meta_score REAL,
    gross REAL,
    description TEXT NOT NULL,
    price INTEGER NOT NULL CHECK(price >= 0),
    certification_id INTEGER NOT NULL REFERENCES certifications(id),
    available INTEGER NOT NULL DEFAULT 1,
    UNIQUE(name,year,time)
);
CREATE TABLE IF NOT EXISTS movie_genres (
    movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    genre_id INTEGER NOT NULL REFERENCES genres(id) ON DELETE CASCADE,
    PRIMARY KEY(movie_id,genre_id)
);
CREATE TABLE IF NOT EXISTS movie_videos (
    movie_id INTEGER PRIMARY KEY REFERENCES movies(id) ON DELETE CASCADE,
    object_name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS movie_stars (
    movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    star_id INTEGER NOT NULL REFERENCES stars(id) ON DELETE CASCADE,
    PRIMARY KEY(movie_id,star_id)
);
CREATE TABLE IF NOT EXISTS movie_directors (
    movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    director_id INTEGER NOT NULL REFERENCES directors(id) ON DELETE CASCADE,
    PRIMARY KEY(movie_id,director_id)
);
CREATE TABLE IF NOT EXISTS favorites (
    user_id INTEGER REFERENCES users(id),
    movie_id INTEGER REFERENCES movies(id) ON DELETE CASCADE,
    PRIMARY KEY(user_id,movie_id)
);
CREATE TABLE IF NOT EXISTS reviews (
    user_id INTEGER REFERENCES users(id),
    movie_id INTEGER REFERENCES movies(id) ON DELETE CASCADE,
    reaction INTEGER CHECK(reaction IN (-1,1)),
    rating INTEGER CHECK(rating BETWEEN 1 AND 10),
    PRIMARY KEY(user_id,movie_id)
);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    parent_id INTEGER REFERENCES comments(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS comment_likes (
    user_id INTEGER REFERENCES users(id),
    comment_id INTEGER REFERENCES comments(id) ON DELETE CASCADE,
    PRIMARY KEY(user_id,comment_id)
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    comment_id INTEGER NOT NULL REFERENCES comments(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS carts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS cart_items (
    id INTEGER PRIMARY KEY,
    cart_id INTEGER NOT NULL REFERENCES carts(id),
    movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(cart_id,movie_id)
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','paid','canceled')),
    total_amount INTEGER NOT NULL,
    checkout_id TEXT UNIQUE,
    checkout_url TEXT,
    refund_requested INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    movie_id INTEGER REFERENCES movies(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    price_at_order INTEGER NOT NULL,
    UNIQUE(order_id,movie_id)
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    order_id INTEGER NOT NULL REFERENCES orders(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status TEXT NOT NULL CHECK(status IN ('successful','canceled','refunded')),
    amount INTEGER NOT NULL,
    external_payment_id TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS payment_items (
    id INTEGER PRIMARY KEY,
    payment_id INTEGER NOT NULL REFERENCES payments(id),
    order_item_id INTEGER NOT NULL REFERENCES order_items(id),
    price_at_payment INTEGER NOT NULL,
    UNIQUE(payment_id,order_item_id)
);
CREATE TABLE IF NOT EXISTS email_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS orders_user_status ON orders(user_id,status);
CREATE INDEX IF NOT EXISTS order_items_movie ON order_items(movie_id);
CREATE INDEX IF NOT EXISTS comments_movie ON comments(movie_id,id);
