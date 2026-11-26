export const STATUTS = ['à voir', 'à postuler', 'postulé', 'entretien', 'refusé', 'ignoré']
export const JOURS = [1, 3, 7, 14, 31]
export const SOURCES = { france_travail: 'France Travail', linkedin: 'LinkedIn', hellowork: 'HelloWork', adzuna: 'Adzuna' }
export const FROM_ALERTS = ['linkedin', 'hellowork'] // offres lues dans les alertes email
export const tier = (n) => (n >= 8 ? 'hi' : n >= 6 ? 'mid' : 'lo')
