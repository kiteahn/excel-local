//! Rust implementation of the Excel Local Lazy domain contracts.
//!
//! The Python application remains the behavioral oracle until every port gate
//! in `../cycles/CYCLE-11.md` passes.

pub mod domain;

#[cfg(feature = "file-io")]
pub mod csv_io;

#[cfg(feature = "file-io")]
pub mod xlsx;

#[cfg(feature = "file-io")]
pub mod inspect;

pub mod privacy;

pub mod approval;

pub mod prepare;
