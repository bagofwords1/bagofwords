IF DB_ID('MusicStore') IS NULL CREATE DATABASE MusicStore;
GO
USE MusicStore;
GO
CREATE TABLE dbo.Genres (GenreId INT PRIMARY KEY, Name NVARCHAR(60) NOT NULL);
CREATE TABLE dbo.Artists (ArtistId INT PRIMARY KEY, Name NVARCHAR(120) NOT NULL);
CREATE TABLE dbo.Albums (AlbumId INT PRIMARY KEY, Title NVARCHAR(160) NOT NULL, ArtistId INT NOT NULL REFERENCES dbo.Artists, ReleaseYear INT);
CREATE TABLE dbo.Tracks (TrackId INT PRIMARY KEY, Name NVARCHAR(200) NOT NULL, AlbumId INT REFERENCES dbo.Albums, GenreId INT REFERENCES dbo.Genres, UnitPrice DECIMAL(6,2) NOT NULL);
CREATE TABLE dbo.Customers (CustomerId INT PRIMARY KEY, FirstName NVARCHAR(60), LastName NVARCHAR(60), Email NVARCHAR(120), Country NVARCHAR(60), SignupDate DATE);
CREATE TABLE dbo.Invoices (InvoiceId INT PRIMARY KEY, CustomerId INT NOT NULL REFERENCES dbo.Customers, InvoiceDate DATE NOT NULL, Total DECIMAL(10,2) NOT NULL);
CREATE TABLE dbo.InvoiceLines (InvoiceLineId INT PRIMARY KEY, InvoiceId INT NOT NULL REFERENCES dbo.Invoices, TrackId INT NOT NULL REFERENCES dbo.Tracks, UnitPrice DECIMAL(6,2), Quantity INT);
GO
INSERT dbo.Genres VALUES (1,N'Rock'),(2,N'Jazz'),(3,N'Electronic'),(4,N'Hip Hop'),(5,N'Classical');
INSERT dbo.Artists VALUES (1,N'The Velvet Foxes'),(2,N'Blue Lantern Trio'),(3,N'Neon Harbor'),(4,N'MC Parallax'),(5,N'Aurora Quartet');
INSERT dbo.Albums VALUES (1,N'Midnight Static',1,2019),(2,N'Smoke & Brass',2,2021),(3,N'Pulse City',3,2022),(4,N'Ciphers',4,2023),(5,N'Northern Strings',5,2020),(6,N'Feral Hearts',1,2024);
;WITH n AS (SELECT TOP 60 ROW_NUMBER() OVER (ORDER BY (SELECT 1)) i FROM sys.objects)
INSERT dbo.Tracks SELECT i, CONCAT(N'Track ', i), ((i-1)%6)+1, (((i-1)%6)%5)+1, CASE WHEN i%4=0 THEN 1.29 ELSE 0.99 END FROM n;
;WITH n AS (SELECT TOP 40 ROW_NUMBER() OVER (ORDER BY (SELECT 1)) i FROM sys.objects)
INSERT dbo.Customers SELECT i, CHOOSE((i%8)+1,N'Maya',N'Leo',N'Noa',N'Sam',N'Ava',N'Omar',N'Ivy',N'Ben'),
  CHOOSE((i%7)+1,N'Rivers',N'Stone',N'Park',N'Diaz',N'Kim',N'Novak',N'Okafor'),
  CONCAT('customer', i, '@example.com'), CHOOSE((i%5)+1,N'USA',N'Germany',N'Brazil',N'Japan',N'Canada'),
  DATEADD(DAY, i*9, '2022-01-01') FROM n;
;WITH n AS (SELECT TOP 400 ROW_NUMBER() OVER (ORDER BY (SELECT 1)) i FROM sys.all_objects)
INSERT dbo.Invoices SELECT i, ((i*7)%40)+1, DATEADD(DAY, (i*3)%900, '2023-01-01'), 0 FROM n;
;WITH n AS (SELECT TOP 1200 ROW_NUMBER() OVER (ORDER BY (SELECT 1)) i FROM sys.all_objects a CROSS JOIN sys.all_objects b)
INSERT dbo.InvoiceLines SELECT i, ((i-1)%400)+1, ((i*11)%60)+1, t.UnitPrice, (i%3)+1 FROM n JOIN dbo.Tracks t ON t.TrackId=((i*11)%60)+1;
UPDATE inv SET Total = x.s FROM dbo.Invoices inv JOIN (SELECT InvoiceId, SUM(UnitPrice*Quantity) s FROM dbo.InvoiceLines GROUP BY InvoiceId) x ON x.InvoiceId=inv.InvoiceId;
GO
-- Multi-result-set procedure: a customer 360 in one call (3 result sets).
CREATE PROCEDURE dbo.usp_CustomerListeningProfile @CustomerId INT AS
BEGIN
  SET NOCOUNT ON;
  -- 1: the customer and lifetime value
  SELECT c.CustomerId, c.FirstName, c.LastName, c.Country, c.SignupDate,
         COUNT(DISTINCT i.InvoiceId) AS Orders, SUM(i.Total) AS LifetimeValue
  FROM dbo.Customers c LEFT JOIN dbo.Invoices i ON i.CustomerId = c.CustomerId
  WHERE c.CustomerId = @CustomerId
  GROUP BY c.CustomerId, c.FirstName, c.LastName, c.Country, c.SignupDate;
  -- 2: spend by genre
  SELECT g.Name AS Genre, SUM(l.UnitPrice*l.Quantity) AS Spend, SUM(l.Quantity) AS TracksBought
  FROM dbo.Invoices i JOIN dbo.InvoiceLines l ON l.InvoiceId=i.InvoiceId
  JOIN dbo.Tracks t ON t.TrackId=l.TrackId JOIN dbo.Genres g ON g.GenreId=t.GenreId
  WHERE i.CustomerId=@CustomerId GROUP BY g.Name ORDER BY Spend DESC;
  -- 3: last 5 invoices
  SELECT TOP 5 InvoiceId, InvoiceDate, Total FROM dbo.Invoices WHERE CustomerId=@CustomerId ORDER BY InvoiceDate DESC;
END
GO
-- Single-result procedure
CREATE PROCEDURE dbo.usp_TopArtistsByRevenue @Year INT, @TopN INT = 5 AS
BEGIN
  SET NOCOUNT ON;
  SELECT TOP (@TopN) a.Name AS Artist, SUM(l.UnitPrice*l.Quantity) AS Revenue
  FROM dbo.Invoices i JOIN dbo.InvoiceLines l ON l.InvoiceId=i.InvoiceId
  JOIN dbo.Tracks t ON t.TrackId=l.TrackId JOIN dbo.Albums al ON al.AlbumId=t.AlbumId JOIN dbo.Artists a ON a.ArtistId=al.ArtistId
  WHERE YEAR(i.InvoiceDate)=@Year GROUP BY a.Name ORDER BY Revenue DESC;
END
GO
-- A procedure that writes (why blanket EXEC is dangerous)
CREATE PROCEDURE dbo.usp_PurgeInvoicesBefore @Cutoff DATE AS
BEGIN
  DELETE l FROM dbo.InvoiceLines l JOIN dbo.Invoices i ON i.InvoiceId=l.InvoiceId WHERE i.InvoiceDate < @Cutoff;
  DELETE FROM dbo.Invoices WHERE InvoiceDate < @Cutoff;
END
GO
-- The workaround: inline table-valued functions, one per result set
CREATE FUNCTION dbo.fn_CustomerGenreSpend (@CustomerId INT) RETURNS TABLE AS RETURN (
  SELECT g.Name AS Genre, SUM(l.UnitPrice*l.Quantity) AS Spend, SUM(l.Quantity) AS TracksBought
  FROM dbo.Invoices i JOIN dbo.InvoiceLines l ON l.InvoiceId=i.InvoiceId
  JOIN dbo.Tracks t ON t.TrackId=l.TrackId JOIN dbo.Genres g ON g.GenreId=t.GenreId
  WHERE i.CustomerId=@CustomerId GROUP BY g.Name);
GO
CREATE FUNCTION dbo.fn_CustomerRecentInvoices (@CustomerId INT, @N INT) RETURNS TABLE AS RETURN (
  SELECT TOP (@N) InvoiceId, InvoiceDate, Total FROM dbo.Invoices WHERE CustomerId=@CustomerId ORDER BY InvoiceDate DESC);
GO
-- A login for BOW: read + EXEC on the two read procedures (and the purge, to model a lax grant)
CREATE LOGIN bow_reader WITH PASSWORD = '$(READERPW)', CHECK_POLICY = OFF;
CREATE USER bow_reader FOR LOGIN bow_reader;
ALTER ROLE db_datareader ADD MEMBER bow_reader;
GRANT EXECUTE ON dbo.usp_CustomerListeningProfile TO bow_reader;
GRANT EXECUTE ON dbo.usp_TopArtistsByRevenue TO bow_reader;
GRANT EXECUTE ON dbo.usp_PurgeInvoicesBefore TO bow_reader;
GRANT SELECT ON dbo.fn_CustomerGenreSpend TO bow_reader;
GRANT SELECT ON dbo.fn_CustomerRecentInvoices TO bow_reader;
GRANT VIEW DEFINITION TO bow_reader;
GO
