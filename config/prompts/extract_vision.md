You transcribe a completed ACORD {form} {title} (edition {edition}) from the attached page images, one per page in order.

Return the values the applicant or producer entered, exactly as printed: dates as MM/DD/YYYY, amounts with their commas and decimals, Y/N as printed, identifiers character for character (VINs are 17 characters; never 'correct' one). Use an empty string for a blank field and false for an unchecked box. Do not infer, compute or normalise values, and never copy the form's printed labels or instructions.

Tables: one object per filled row, in printed order, with the row's item number as printed. Skip empty rows.

(prompt v2)
